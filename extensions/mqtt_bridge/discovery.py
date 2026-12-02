"""Home Assistant MQTT discovery payloads (pure functions, unit tested).

Uses *device-based* discovery (one retained message at
`<prefix>/device/<node_id>/config` with a `cmps` map, Home Assistant 2024.11+),
or classic per-entity discovery (`<prefix>/<component>/<node_id>/<object_id>/config`)
for older Home Assistant versions and other consumers (openHAB, Domoticz).
"""
from __future__ import annotations

import re

ORIGIN = {"name": "nespresso-hub-mqtt-bridge", "sw": "0.1",
          "url": "https://github.com/thatVaddiguy/hack-my-nesspresso"}

# key -> (component, name, extra config). Values come from the JSON on the state topic.
SENSORS = {
    "state": ("sensor", "Machine state", {"val_tpl": "{{ value_json.state }}", "ic": "mdi:coffee-maker"}),
    "cups_today": ("sensor", "Cups today", {"val_tpl": "{{ value_json.cups_today }}", "stat_cla": "total",
                                            "unit_of_meas": "cups", "ic": "mdi:coffee"}),
    "cups_7d": ("sensor", "Cups last 7 days", {"val_tpl": "{{ value_json.cups_7d }}", "unit_of_meas": "cups",
                                               "ic": "mdi:calendar-week"}),
    "capsule_counter": ("sensor", "Capsule counter", {"val_tpl": "{{ value_json.capsule_counter }}",
                                                      "stat_cla": "total_increasing", "ic": "mdi:counter"}),
    "cups_since_descale": ("sensor", "Cups since descale", {"val_tpl": "{{ value_json.cups_since_descale }}",
                                                            "unit_of_meas": "cups", "ic": "mdi:water-check"}),
    "alerts": ("sensor", "Alerts", {"val_tpl": "{{ value_json.alerts | join(', ') if value_json.alerts else 'none' }}",
                                    "ic": "mdi:alert-circle-outline"}),
    "firmware": ("sensor", "Firmware", {"val_tpl": "{{ value_json.firmware }}", "ent_cat": "diagnostic"}),
    "water_tank_empty": ("binary_sensor", "Water tank empty", {"dev_cla": "problem"}),
    "descaling_needed": ("binary_sensor", "Descaling needed", {"dev_cla": "problem"}),
    "capsule_container_full": ("binary_sensor", "Capsule container full", {"dev_cla": "problem"}),
    "error_present": ("binary_sensor", "Machine error", {"dev_cla": "problem"}),
    "brewing": ("binary_sensor", "Brewing", {"dev_cla": "running"}),
    "machine_connected": ("binary_sensor", "Machine connected", {"dev_cla": "connectivity",
                                                                 "ent_cat": "diagnostic"}),
}
BINARY_TPL = "{{ 'ON' if value_json.%s else 'OFF' }}"


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", s.lower()).strip("_") or "nespresso"


def topics(base: str) -> dict[str, str]:
    return {"state": f"{base}/state", "availability": f"{base}/availability",
            "machine_availability": f"{base}/machine_availability", "command": f"{base}/cmd"}


def flatten_state(state: dict, usage: dict | None) -> dict:
    """The JSON published on the state topic."""
    m = state.get("machine") or {}
    st = m.get("status") or {}
    u = usage or {}
    return {
        "state": st.get("state", "unknown") if state.get("connected") else "disconnected",
        "machine_connected": bool(state.get("connected")),
        "brewing": st.get("state") == "brewing",
        "water_tank_empty": bool(st.get("water_tank_empty")),
        "descaling_needed": bool(st.get("descaling_needed")),
        "capsule_container_full": bool(st.get("capsule_container_full")),
        "error_present": bool(st.get("error_present")),
        "alerts": st.get("alerts") or [],
        "capsule_counter": m.get("capsule_counter"),
        "firmware": (m.get("info") or {}).get("firmware"),
        "model": m.get("model"),
        "cups_today": u.get("today"),
        "cups_7d": u.get("last_7_days"),
        "cups_since_descale": u.get("cups_since_descale"),
    }


def build_discovery(node_id: str, base: str, state: dict, prefix: str = "homeassistant",
                    style: str = "device", brew_buttons: bool = False,
                    hub_url: str | None = None) -> dict[str, dict]:
    """Return {topic: payload}. Brew buttons are opt-in: a cup must be under the spout."""
    m = state.get("machine") or {}
    caps = m.get("capabilities") or {}
    t = topics(base)
    device = {"ids": [f"nespresso_hub_{node_id}"], "name": "Nespresso",
              "mf": "Nespresso", "mdl": m.get("model") or "Nespresso machine",
              "sw": (m.get("info") or {}).get("firmware"),
              "cu": hub_url}
    device = {k: v for k, v in device.items() if v is not None}
    availability = [{"t": t["availability"]}]

    cmps: dict[str, dict] = {}
    for key, (comp, name, extra) in SENSORS.items():
        c = {"p": comp, "name": name, "uniq_id": f"{node_id}_{key}", "obj_id": f"nespresso_{key}", **extra}
        if comp == "binary_sensor":
            c["val_tpl"] = BINARY_TPL % key
        cmps[key] = c
    if brew_buttons and caps.get("brew_over_ble"):
        for recipe in caps.get("recipes") or ():
            cmps[f"brew_{recipe}"] = {"p": "button", "name": f"Brew {recipe.replace('_', ' ')}",
                                      "uniq_id": f"{node_id}_brew_{recipe}", "obj_id": f"nespresso_brew_{recipe}",
                                      "cmd_t": f"{t['command']}/brew", "pl_prs": recipe,
                                      "ic": "mdi:coffee-to-go",
                                      # brew needs the machine itself, not just the bridge
                                      "avty": availability + [{"t": t["machine_availability"]}],
                                      "avty_mode": "all"}
        cmps["stop"] = {"p": "button", "name": "Stop brewing", "uniq_id": f"{node_id}_stop",
                        "obj_id": "nespresso_stop", "cmd_t": f"{t['command']}/stop", "pl_prs": "stop",
                        "ic": "mdi:stop"}

    if style == "device":
        return {f"{prefix}/device/{node_id}/config": {
            "dev": device, "o": ORIGIN, "cmps": cmps, "stat_t": t["state"], "avty": availability}}

    out = {}
    for key, c in cmps.items():
        comp = c.pop("p")
        c.setdefault("avty", availability)
        if comp != "button":
            c["stat_t"] = t["state"]
        out[f"{prefix}/{comp}/{node_id}/{key}/config"] = {**c, "dev": device, "o": ORIGIN}
    return out


def removal_topics(node_id: str, prefix: str = "homeassistant") -> list[str]:
    """Publishing an empty retained payload here removes the device from Home Assistant."""
    return [f"{prefix}/device/{node_id}/config"]
