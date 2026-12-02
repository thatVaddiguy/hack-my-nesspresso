"""Turn successive `/api/state` payloads into discrete events.

The hub streams the *whole* state on every change. Sidecars care about edges:
"tank just went empty", "brew finished", "hub lost the machine". `Tracker`
keeps the previous payload and emits `HubEvent`s for rising/falling edges.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

# status flag -> (event kind, title, severity)
ALERT_FLAGS = {
    "water_tank_empty": ("tank_empty", "Water tank empty", "warning"),
    "descaling_needed": ("descale_needed", "Descaling needed", "warning"),
    "capsule_container_full": ("container_full", "Used-capsule container full", "warning"),
    "cleaning_needed": ("cleaning_needed", "Cleaning needed", "info"),
    "error_present": ("machine_error", "Machine reports an error", "critical"),
    "capsule_stock_low": ("stock_low", "Capsule stock low (machine counter)", "info"),
}


@dataclass
class HubEvent:
    kind: str            # brew_started, brew_done, tank_empty, tank_empty_cleared, hub_disconnected, ...
    title: str
    message: str = ""
    severity: str = "info"   # info | warning | critical
    ts: float = field(default_factory=time.time)
    data: dict = field(default_factory=dict)

    @property
    def cleared(self) -> bool:
        return self.kind.endswith("_cleared") or self.kind in ("hub_connected",)


def status_of(state: dict | None) -> dict:
    return ((state or {}).get("machine") or {}).get("status") or {}


class Tracker:
    def __init__(self):
        self.prev: dict | None = None
        self.brew_started_at: float | None = None

    def update(self, state: dict, now: float | None = None) -> list[HubEvent]:
        now = now or time.time()
        prev, self.prev = self.prev, state
        out: list[HubEvent] = []
        if prev is None:
            # first payload: report alerts that are already active so a fresh sidecar is not silent
            for flag, (kind, title, sev) in ALERT_FLAGS.items():
                if status_of(state).get(flag):
                    out.append(HubEvent(kind, title, "active when the listener started", sev, now))
            return out

        was_conn, is_conn = bool(prev.get("connected")), bool(state.get("connected"))
        if was_conn and not is_conn:
            out.append(HubEvent("hub_disconnected", "Hub lost the machine", state.get("error") or "", "warning", now))
        elif is_conn and not was_conn:
            out.append(HubEvent("hub_connected", "Hub reconnected to the machine", "", "info", now))

        ps, cs = status_of(prev), status_of(state)
        model = ((state.get("machine") or {}).get("model")) or "machine"
        if cs.get("state") == "brewing" and ps.get("state") != "brewing":
            self.brew_started_at = now
            out.append(HubEvent("brew_started", "Brewing", f"{model} started brewing", "info", now))
        if ps.get("state") == "brewing" and cs.get("state") not in (None, "brewing"):
            dur = now - self.brew_started_at if self.brew_started_at else None
            msg = f"took {dur:.0f} s" if dur else ""
            out.append(HubEvent("brew_done", "Coffee is ready", msg, "info", now,
                                {"duration_s": round(dur, 1) if dur else None}))
            self.brew_started_at = None

        for flag, (kind, title, sev) in ALERT_FLAGS.items():
            a, b = bool(ps.get(flag)), bool(cs.get(flag))
            if b and not a:
                out.append(HubEvent(kind, title, "", sev, now))
            elif a and not b:
                out.append(HubEvent(f"{kind}_cleared", f"{title}: cleared", "", "info", now))
        return out


def brew_events_from_usage(usage: dict, after_ts: float) -> list[dict]:
    """New brew rows (oldest first) from a `usage` payload's `recent` list."""
    rows = [r for r in usage.get("recent", []) if r.get("kind") == "brew" and r.get("ts", 0) > after_ts]
    return sorted(rows, key=lambda r: r["ts"])
