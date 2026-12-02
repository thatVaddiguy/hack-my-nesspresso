"""Prometheus text exposition (format 0.0.4) from hub payloads. No client library needed."""
from __future__ import annotations

ALERT_FLAGS = ("water_tank_empty", "descaling_needed", "capsule_container_full", "cleaning_needed",
               "error_present", "capsule_stock_low")
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


def _esc(v) -> str:
    return str(v).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


class _Out:
    def __init__(self):
        self.lines: list[str] = []
        self._declared: set[str] = set()

    def metric(self, name: str, kind: str, help_: str, value, labels: dict | None = None):
        if value is None:
            return
        if name not in self._declared:
            self.lines += [f"# HELP {name} {help_}", f"# TYPE {name} {kind}"]
            self._declared.add(name)
        lab = ""
        if labels:
            lab = "{" + ",".join(f'{k}="{_esc(v)}"' for k, v in labels.items()) + "}"
        if isinstance(value, bool):
            value = int(value)
        self.lines.append(f"{name}{lab} {value}")


def render(state: dict | None, usage: dict | None, extra: dict | None = None) -> str:
    o = _Out()
    state, usage = state or {}, usage or {}
    m = state.get("machine") or {}
    st = m.get("status") or {}
    info = m.get("info") or {}

    o.metric("nespresso_up", "gauge", "1 if the hub currently has a Bluetooth link to the machine",
             bool(state.get("connected")))
    if m:
        o.metric("nespresso_machine_info", "gauge", "Static machine metadata", 1,
                 {"model": m.get("model") or "", "firmware": info.get("firmware") or "",
                  "address": m.get("address") or "", "demo": str(bool(state.get("demo"))).lower()})
    if st.get("state"):
        o.metric("nespresso_machine_state", "gauge", "Current machine state (the label carries the state)", 1,
                 {"state": st["state"]})
        o.metric("nespresso_brewing", "gauge", "1 while brewing", st.get("state") == "brewing")
    for flag in ALERT_FLAGS:
        if flag in st:
            o.metric("nespresso_alert", "gauge", "Machine alert flags (1 = active)", bool(st.get(flag)),
                     {"alert": flag})
    o.metric("nespresso_capsule_counter", "gauge", "Machine capsule counter (3A15)", m.get("capsule_counter"))
    o.metric("nespresso_water_hardness", "gauge", "Configured water hardness level 0-4", m.get("water_hardness"))
    o.metric("nespresso_state_updated_timestamp_seconds", "gauge", "When the hub last heard from the machine",
             state.get("updated_at"))

    o.metric("nespresso_cups_logged_total", "counter", "All brews logged by the hub", usage.get("all_time_logged"))
    o.metric("nespresso_cups_today", "gauge", "Brews logged today", usage.get("today"))
    o.metric("nespresso_cups_last_7_days", "gauge", "Brews logged in the last 7 days", usage.get("last_7_days"))
    o.metric("nespresso_cups_since_descale", "gauge", "Brews since the last logged descale",
             usage.get("cups_since_descale"))
    o.metric("nespresso_last_brew_timestamp_seconds", "gauge", "Time of the last logged brew",
             usage.get("last_brew_ts"))
    o.metric("nespresso_last_descale_timestamp_seconds", "gauge", "Time of the last logged descale",
             usage.get("last_descale_ts"))
    o.metric("nespresso_streak_days", "gauge", "Consecutive days with at least one cup", usage.get("streak_days"))
    days = usage.get("days")
    for r in usage.get("recipes") or []:
        o.metric("nespresso_recipe_cups_window", "gauge", "Brews per recipe within the usage window",
                 r.get("cups"), {"recipe": r.get("recipe"), "window_days": days})
    o.metric("nespresso_tank_empty_events_window", "gauge", "Tank-empty alerts within the usage window",
             usage.get("tank_empty_events"), {"window_days": days} if days else None)
    for k, v in (extra or {}).items():
        o.metric(k, "gauge", k.replace("_", " "), v)
    return "\n".join(o.lines) + "\n"
