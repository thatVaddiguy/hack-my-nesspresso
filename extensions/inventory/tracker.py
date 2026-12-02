"""Capsule inventory, caffeine and cost tracking (own SQLite file, never touches usage.db).

Each brew the hub logs (seen via the SSE `usage` event's `recent` list) consumes
one capsule of the type mapped to its recipe, and adds that capsule's caffeine
and price to the day's totals.

Caffeine figures are ESTIMATES. Nespresso's own FAQ gives ranges, not values:
Original espresso ~50-130 mg, lungo ~70-110 mg; Vertuo espresso ~60-150 mg,
Gran Lungo ~120-200 mg (see docs/ROADMAP.md sources). Set the real value per
capsule with `add --caffeine`.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

# mg per cup when the capsule row has no value of its own (mid-range estimates, see module doc)
DEFAULT_CAFFEINE_MG = {"ristretto": 60, "espresso": 60, "lungo": 90, "americano": 90,
                       "custom": 75, "at_machine": 75, "hot_water": 0}
NO_CAPSULE = {"hot_water"}
DEFAULT_CAPSULE = "house"

SCHEMA = """
CREATE TABLE IF NOT EXISTS stock (
  capsule TEXT PRIMARY KEY, count INTEGER NOT NULL DEFAULT 0, price REAL,
  caffeine_mg REAL, low_at INTEGER NOT NULL DEFAULT 10);
CREATE TABLE IF NOT EXISTS consumed (
  ts REAL PRIMARY KEY, recipe TEXT, capsule TEXT, caffeine_mg REAL, cost REAL);
CREATE TABLE IF NOT EXISTS recipe_map (recipe TEXT PRIMARY KEY, capsule TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


@dataclass
class Consumption:
    ts: float
    recipe: str
    capsule: str | None
    caffeine_mg: float
    cost: float
    stock_left: int | None
    low: bool


class Inventory:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.lock = threading.Lock()
        with self.lock:
            self.db.executescript(SCHEMA)
            self.db.execute("INSERT OR IGNORE INTO kv VALUES ('tracking_since', ?)", (str(time.time()),))
            self.db.commit()

    # ------------------------------------------------------------ config
    def add_stock(self, capsule: str, count: int, price: float | None = None,
                  caffeine_mg: float | None = None, low_at: int | None = None) -> int:
        with self.lock:
            self.db.execute("INSERT INTO stock(capsule, count) VALUES (?, 0) ON CONFLICT(capsule) DO NOTHING",
                            (capsule,))
            self.db.execute("UPDATE stock SET count = count + ? WHERE capsule = ?", (count, capsule))
            for col, val in (("price", price), ("caffeine_mg", caffeine_mg), ("low_at", low_at)):
                if val is not None:
                    self.db.execute(f"UPDATE stock SET {col} = ? WHERE capsule = ?", (val, capsule))
            self.db.commit()
            return self.db.execute("SELECT count FROM stock WHERE capsule=?", (capsule,)).fetchone()[0]

    def map_recipe(self, recipe: str, capsule: str) -> None:
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO recipe_map VALUES (?,?)", (recipe, capsule))
            self.db.commit()

    def capsule_for(self, recipe: str) -> str | None:
        if recipe in NO_CAPSULE:
            return None
        with self.lock:
            r = self.db.execute("SELECT capsule FROM recipe_map WHERE recipe=?", (recipe,)).fetchone()
        return r[0] if r else DEFAULT_CAPSULE

    def get(self, k: str, default=None):
        with self.lock:
            r = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return r[0] if r else default

    def set(self, k: str, v) -> None:
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (k, str(v)))
            self.db.commit()

    # ------------------------------------------------------------ events
    def consume(self, ts: float, recipe: str | None) -> Consumption | None:
        """Record one brew. Idempotent per timestamp (safe to replay after reconnects)."""
        recipe = (recipe or "at_machine").lower()
        capsule = self.capsule_for(recipe)
        with self.lock:
            if self.db.execute("SELECT 1 FROM consumed WHERE ts=?", (ts,)).fetchone():
                return None
            row = self.db.execute("SELECT count, price, caffeine_mg, low_at FROM stock WHERE capsule=?",
                                  (capsule,)).fetchone() if capsule else None
            count, price, mg, low_at = row if row else (None, None, None, 10)
            caffeine = mg if mg is not None else DEFAULT_CAFFEINE_MG.get(recipe, 75)
            if capsule is None:
                caffeine = 0.0
            cost = float(price or 0) if capsule else 0.0
            left = None
            if row:
                left = max(0, count - 1)
                self.db.execute("UPDATE stock SET count=? WHERE capsule=?", (left, capsule))
            self.db.execute("INSERT INTO consumed VALUES (?,?,?,?,?)", (ts, recipe, capsule, caffeine, cost))
            self.db.commit()
        return Consumption(ts, recipe, capsule, caffeine, cost, left,
                           low=left is not None and left <= (low_at or 0))

    # ------------------------------------------------------------ report
    def report(self, now: float | None = None, lead_days: int = 3, rate_days: int = 14) -> dict:
        now = now or time.time()
        day0 = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
        month0 = day0.replace(day=1)
        with self.lock:
            stock = self.db.execute("SELECT capsule, count, price, caffeine_mg, low_at FROM stock "
                                    "ORDER BY capsule").fetchall()
            rows = self.db.execute("SELECT ts, recipe, capsule, caffeine_mg, cost FROM consumed WHERE ts >= ?",
                                   (min(month0.timestamp(), now - rate_days * 86400),)).fetchall()

        def total(since: float, idx: int) -> float:
            return round(sum(r[idx] or 0 for r in rows if r[0] >= since), 2)

        # a fresh install has little history: average over the days actually tracked (min 1)
        started = float(self.get("tracking_since", now - rate_days * 86400))
        rate_days = min(rate_days, max(1.0, (now - started) / 86400))
        rate_since = now - rate_days * 86400
        out_stock = []
        for capsule, count, price, mg, low_at in stock:
            used = sum(1 for r in rows if r[2] == capsule and r[0] >= rate_since)
            per_day = used / rate_days
            days_left = round(count / per_day, 1) if per_day else None
            reorder_by = None
            if days_left is not None:
                reorder_by = (datetime.fromtimestamp(now) + timedelta(days=max(0, days_left - lead_days))).date()
            out_stock.append({"capsule": capsule, "count": count, "low_at": low_at, "low": count <= low_at,
                              "price": price, "caffeine_mg": mg, "per_day": round(per_day, 2),
                              "days_left": days_left,
                              "reorder_by": reorder_by.isoformat() if reorder_by else None})
        return {
            "stock": out_stock,
            "caffeine_mg_today": total(day0.timestamp(), 3),
            "caffeine_mg_7d_avg": round(total(now - 7 * 86400, 3) / 7, 1),
            "cups_today": sum(1 for r in rows if r[0] >= day0.timestamp()),
            "cost_today": total(day0.timestamp(), 4),
            "cost_month": total(month0.timestamp(), 4),
            "caffeine_note": "estimates unless set per capsule with --caffeine",
        }
