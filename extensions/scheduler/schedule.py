"""Scheduled brew with safety interlocks (pure logic, unit tested).

SAFETY: a remote brew dispenses hot liquid whether or not a cup is there. The
machine cannot tell us a cup is under the spout or that a fresh capsule is
loaded. So a schedule only fires when a person has *armed* it (placed a cup and
a capsule, then tapped "arm") within the last `arm_ttl` hours, and every arm is
consumed by one brew. On top of that the machine must be connected, idle
(`ready`), alert-free, and of a model that accepts remote brew (Expert,
Prodigio, Vertuo Next; NOT Vertuo Pop / Creatista / Lattissima / Up / Barista).

There is no documented "pre-heat" command over BLE; a brew is the only remote
action that heats the machine.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def parse_days(spec: str) -> frozenset[int]:
    spec = spec.strip().lower()
    if spec in ("", "daily", "*"):
        return frozenset(range(7))
    if spec == "weekdays":
        return frozenset(range(5))
    if spec == "weekends":
        return frozenset({5, 6})
    out: set[int] = set()
    for part in spec.split(","):
        if "-" in part:
            a, b = (DAYS.index(x.strip()[:3]) for x in part.split("-", 1))
            out.update(range(a, b + 1) if a <= b else [*range(a, 7), *range(0, b + 1)])
        else:
            out.add(DAYS.index(part.strip()[:3]))
    return frozenset(out)


@dataclass(frozen=True)
class Entry:
    hour: int
    minute: int
    days: frozenset[int]
    recipe: str
    temperature: str = "medium"

    @classmethod
    def parse(cls, spec: str) -> "Entry":
        """'07:05=espresso', '07:05@mon-fri=lungo', '09:30@weekends=americano:high'."""
        m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})(?:@([a-z,\-*]+))?\s*=\s*([a-z_]+)(?::(low|medium|high))?\s*",
                         spec.lower())
        if not m:
            raise ValueError(f"bad schedule {spec!r}; expected HH:MM[@days]=recipe[:temperature]")
        h, mi, days, recipe, temp = m.groups()
        if not (0 <= int(h) < 24 and 0 <= int(mi) < 60):
            raise ValueError(f"bad time in {spec!r}")
        return cls(int(h), int(mi), parse_days(days or "daily"), recipe, temp or "medium")

    @property
    def key(self) -> str:
        return f"{self.hour:02d}:{self.minute:02d}={self.recipe}"

    def due_at(self, day: datetime) -> datetime:
        return day.replace(hour=self.hour, minute=self.minute, second=0, microsecond=0)


@dataclass
class ArmState:
    armed_at: float | None = None
    fired: dict[str, str] = field(default_factory=dict)   # entry key -> ISO date already handled
    log: list[dict] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> "ArmState":
        try:
            d = json.loads(path.read_text())
            return cls(d.get("armed_at"), d.get("fired", {}), d.get("log", [])[-50:])
        except (OSError, ValueError):
            return cls()

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=1))
        tmp.replace(path)


def safety_problems(state: dict | None, recipe: str, armed_at: float | None, now: float,
                    arm_ttl_h: float = 14, require_arm: bool = True) -> list[str]:
    """Every reason the brew must NOT happen. Empty list = safe to send."""
    problems: list[str] = []
    if require_arm:
        if armed_at is None:
            problems.append("not armed: place a cup and capsule, then arm the schedule")
        elif now - armed_at > arm_ttl_h * 3600:
            problems.append(f"arm expired (armed {(now - armed_at) / 3600:.1f} h ago, limit {arm_ttl_h} h)")
    if not state:
        return problems + ["hub unreachable"]
    if not state.get("connected"):
        problems.append(f"machine not connected ({state.get('error') or 'unknown'})")
    m = state.get("machine") or {}
    caps = m.get("capabilities") or {}
    st = m.get("status") or {}
    if caps and not caps.get("brew_over_ble"):
        problems.append(f"{m.get('model', 'this model')} does not accept remote brew")
    if caps.get("recipes") and recipe not in caps["recipes"]:
        problems.append(f"recipe {recipe!r} not supported (have {', '.join(caps['recipes'])})")
    if st.get("state") != "ready":
        problems.append(f"machine is {st.get('state', 'unknown')}, not ready")
    if st.get("alerts"):
        problems.append("alerts active: " + ", ".join(st["alerts"]))
    if st.get("slider_closed") is False:
        problems.append("capsule slider is open")
    return problems


TRANSIENT_PREFIXES = ("machine is ", "machine not connected", "hub unreachable")


def all_transient(problems: list[str]) -> bool:
    """Problems that may clear within seconds (machine busy heating/brewing, BLE reconnecting)."""
    return bool(problems) and all(p.startswith(TRANSIENT_PREFIXES) for p in problems)


def due_entries(entries: list[Entry], fired: dict[str, str], now: datetime,
                grace: timedelta = timedelta(minutes=3)) -> list[tuple[Entry, str]]:
    """Entries whose time is now (within `grace`) and that have not been handled today.
    Returns (entry, status): 'due', 'last_chance' (end of the window) or 'missed' (window passed)."""
    out = []
    today = now.date().isoformat()
    for e in entries:
        if now.weekday() not in e.days or fired.get(e.key) == today:
            continue
        t = e.due_at(now)
        if t <= now <= t + grace:
            out.append((e, "due" if now < t + grace else "last_chance"))
        elif now > t + grace and now - t < timedelta(hours=1):
            out.append((e, "missed"))
    return out


def now_ts() -> float:
    return time.time()
