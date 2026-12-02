"""Fakes shared by the extension tests (a mock hub over httpx.MockTransport). No network."""
from __future__ import annotations

import copy
import json

import httpx

EXPERT_CAPS = {"name": "Expert / Expert&Milk", "family": "original", "brew_over_ble": True, "temperature": True,
               "custom_recipe": True, "capsule_counter": True, "water_hardness": True, "milk": False,
               "wifi": False, "recipes": ["ristretto", "espresso", "lungo", "hot_water", "americano"]}


def make_state(state="ready", connected=True, caps=None, **flags) -> dict:
    alerts = []
    names = {"water_tank_empty": "Water tank empty", "descaling_needed": "Descaling needed",
             "capsule_container_full": "Used-capsule container full", "error_present": "Machine reports an error"}
    for k, v in flags.items():
        if v and k in names:
            alerts.append(names[k])
    status = {"state": state, "state_code": 2, "water_tank_empty": False, "descaling_needed": False,
              "capsule_container_full": False, "cleaning_needed": False, "error_present": False,
              "milk_frother_running": False, "capsule_stock_low": False, "slider_closed": True, **flags,
              "alerts": alerts}
    return {"demo": True, "connected": connected, "error": None if connected else "link dropped",
            "updated_at": 1_700_000_000.0, "server_time": 1_700_000_000.0,
            "machine": {"address": "SIM:00", "model_key": "expert", "model": "Expert / Expert&Milk",
                        "capabilities": copy.deepcopy(caps or EXPERT_CAPS), "status": status,
                        "info": {"firmware": "5.1"}, "capsule_counter": 412, "water_hardness": 3},
            "hub": {"capsule_price": 0.85}}


def make_usage(recent=None, **kw) -> dict:
    u = {"days": 30, "today": 3, "last_7_days": 18, "all_time_logged": 140, "cups_since_descale": 100,
         "last_brew_ts": 1_700_000_000.0, "last_descale_ts": 1_696_000_000.0, "streak_days": 5,
         "recipes": [{"recipe": "espresso", "cups": 40}, {"recipe": "lungo", "cups": 30}],
         "tank_empty_events": 2, "recent": recent or []}
    u.update(kw)
    return u


def sse_body(*events: tuple[str, dict]) -> bytes:
    out = "retry: 3000\n\n: ping\n\n"
    for kind, data in events:
        out += f"event: {kind}\ndata: {json.dumps(data)}\n\n"
    return out.encode()


class FakeHub:
    """httpx.MockTransport handler emulating the hub's public API."""

    def __init__(self, state=None, usage=None, stream_events=(), brew_status=200):
        self.state = state or make_state()
        self.usage = usage or make_usage()
        self.stream_events = list(stream_events)
        self.brew_status = brew_status
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        p = request.url.path
        if p == "/api/state":
            return httpx.Response(200, json=self.state)
        if p == "/api/usage":
            return httpx.Response(200, json=self.usage)
        if p == "/api/stream":
            return httpx.Response(200, content=sse_body(*self.stream_events),
                                  headers={"content-type": "text/event-stream"})
        if p == "/api/brew":
            body = json.loads(request.content)
            if self.brew_status != 200:
                return httpx.Response(self.brew_status, json={"detail": "nope"})
            return httpx.Response(200, json={"sent": "0305070400000000000" + str(len(body["recipe"]) % 10),
                                             "simulated": True})
        if p == "/api/stop":
            return httpx.Response(200, json={"sent": "03060102"})
        return httpx.Response(404, json={"detail": "not found"})

    @property
    def transport(self):
        return httpx.MockTransport(self)

