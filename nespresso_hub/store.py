"""SQLite usage log.

The machine has no brew history over BLE - only a capsule counter and live
state. The hub turns state transitions into history: every entry into
`brewing` is a cup, plus maintenance events (descaling, tank empty, ...).
"""
from __future__ import annotations

import sqlite3
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  ts REAL NOT NULL, kind TEXT NOT NULL, detail TEXT, value REAL
);
CREATE INDEX IF NOT EXISTS ix_events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""
# kinds: brew(detail=recipe), descale, tank_empty, container_full, error, counter(value)


class Store:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)

    def add(self, kind: str, detail: str | None = None, value: float | None = None, ts: float | None = None):
        with self._lock:
            self._db.execute("INSERT INTO events VALUES (?,?,?,?)", (ts or time.time(), kind, detail, value))
            self._db.commit()

    def add_many(self, rows):
        with self._lock:
            self._db.executemany("INSERT INTO events VALUES (?,?,?,?)", rows)
            self._db.commit()

    def count(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    def get(self, k: str, default=None):
        with self._lock:
            r = self._db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return r[0] if r else default

    def set(self, k: str, v) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (k, str(v)))
            self._db.commit()

    def events(self, since: float, kinds: tuple[str, ...] | None = None):
        q = "SELECT ts, kind, detail, value FROM events WHERE ts >= ?"
        args: list = [since]
        if kinds:
            q += f" AND kind IN ({','.join('?' * len(kinds))})"
            args += list(kinds)
        with self._lock:
            return self._db.execute(q + " ORDER BY ts", args).fetchall()

    def last(self, kind: str):
        with self._lock:
            r = self._db.execute("SELECT ts FROM events WHERE kind=? ORDER BY ts DESC LIMIT 1", (kind,)).fetchone()
        return r[0] if r else None

    # ---------------------------------------------------------------- report
    def usage(self, days: int = 30, now: float | None = None) -> dict:
        now = now or time.time()
        today = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
        start = today - timedelta(days=days - 1)
        brews = [r for r in self.events(start.timestamp(), ("brew",))]

        per_day = {(start + timedelta(days=i)).date().isoformat(): 0 for i in range(days)}
        heat = defaultdict(int)       # (weekday, hour) -> cups
        recipes = Counter()
        for ts, _, recipe, _ in brews:
            d = datetime.fromtimestamp(ts)
            per_day[d.date().isoformat()] = per_day.get(d.date().isoformat(), 0) + 1
            heat[(d.weekday(), d.hour)] += 1
            recipes[recipe or "at_machine"] += 1

        last_descale = self.last("descale")
        since_descale = len(self.events(last_descale, ("brew",))) if last_descale else None
        week_start = today - timedelta(days=6)
        week = sum(v for k, v in per_day.items() if k >= week_start.date().isoformat())

        # streak = consecutive days (ending today or yesterday) with >= 1 cup
        streak, d = 0, today
        if per_day.get(d.date().isoformat(), 0) == 0:
            d -= timedelta(days=1)
        while per_day.get(d.date().isoformat(), 0) > 0:
            streak += 1
            d -= timedelta(days=1)

        hours = [datetime.fromtimestamp(t).hour + datetime.fromtimestamp(t).minute / 60 for t, *_ in brews]
        first_cups = {}
        for t, *_ in brews:
            day = datetime.fromtimestamp(t).date()
            first_cups.setdefault(day, datetime.fromtimestamp(t))
        avg_first = (sum(x.hour + x.minute / 60 for x in first_cups.values()) / len(first_cups)) if first_cups else None

        return {
            "days": days,
            "total_in_range": len(brews),
            "today": per_day.get(today.date().isoformat(), 0),
            "last_7_days": week,
            "avg_per_day": round(len(brews) / days, 2),
            "streak_days": streak,
            "per_day": [{"date": k, "cups": v} for k, v in per_day.items()],
            "heatmap": [{"weekday": w, "hour": h, "cups": c} for (w, h), c in sorted(heat.items())],
            "recipes": [{"recipe": k, "cups": v} for k, v in recipes.most_common()],
            "peak_hour": max(range(24), key=lambda h: sum(1 for x in hours if int(x) == h)) if hours else None,
            "avg_first_cup_hour": round(avg_first, 2) if avg_first is not None else None,
            "last_descale_ts": last_descale,
            "cups_since_descale": since_descale,
            "tank_empty_events": len(self.events(start.timestamp(), ("tank_empty",))),
            "container_full_events": len(self.events(start.timestamp(), ("container_full",))),
            "all_time_logged": len(self.events(0, ("brew",))),
            "last_brew_ts": self.last("brew"),
            "recent": [{"ts": t, "kind": k, "detail": d}
                       for t, k, d, _ in self.events(now - 86400 * 2)][-12:][::-1],
        }
