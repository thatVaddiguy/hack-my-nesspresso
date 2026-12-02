import asyncio
import json

from extensions.common.hubclient import HubClient
from extensions.mqtt_bridge import discovery as D
from extensions.mqtt_bridge.bridge import Bridge

from hubfakes import FakeHub, make_state, make_usage

POP_CAPS = {"name": "Vertuo Pop", "family": "vertuo", "brew_over_ble": False, "recipes": []}


class FakeMqtt:
    def __init__(self):
        self.pub: dict[str, tuple[str, bool]] = {}
        self.subs: list[str] = []

    def publish(self, topic, payload, retain=False):
        self.pub[topic] = (payload, retain)

    def subscribe(self, topic):
        self.subs.append(topic)

    def json(self, topic):
        return json.loads(self.pub[topic][0])


def test_device_discovery_payload():
    out = D.build_discovery("kitchen", "nespresso_hub/kitchen", make_state(), hub_url="http://pi:8077")
    (topic, p), = out.items()
    assert topic == "homeassistant/device/kitchen/config"
    assert p["dev"]["ids"] == ["nespresso_hub_kitchen"] and p["dev"]["cu"] == "http://pi:8077"
    assert p["stat_t"] == "nespresso_hub/kitchen/state" and p["o"]["name"]
    assert p["cmps"]["water_tank_empty"]["p"] == "binary_sensor"
    assert p["cmps"]["water_tank_empty"]["val_tpl"] == "{{ 'ON' if value_json.water_tank_empty else 'OFF' }}"
    assert not any(c["p"] == "button" for c in p["cmps"].values())     # brew buttons are opt-in
    assert len({c["uniq_id"] for c in p["cmps"].values()}) == len(p["cmps"])


def test_brew_buttons_only_for_models_that_brew():
    p = D.build_discovery("k", "b", make_state(), brew_buttons=True)["homeassistant/device/k/config"]
    buttons = {k: c for k, c in p["cmps"].items() if c["p"] == "button"}
    assert set(buttons) == {"brew_ristretto", "brew_espresso", "brew_lungo", "brew_hot_water", "brew_americano",
                            "stop"}
    assert buttons["brew_espresso"]["cmd_t"] == "b/cmd/brew" and buttons["brew_espresso"]["pl_prs"] == "espresso"
    assert buttons["brew_espresso"]["avty_mode"] == "all"
    pop = D.build_discovery("k", "b", make_state(caps=POP_CAPS), brew_buttons=True)
    assert not any(c["p"] == "button" for c in pop["homeassistant/device/k/config"]["cmps"].values())


def test_entity_style_discovery_topics():
    out = D.build_discovery("k", "b", make_state(), style="entity", brew_buttons=True)
    assert "homeassistant/sensor/k/cups_today/config" in out
    assert "homeassistant/binary_sensor/k/brewing/config" in out
    btn = out["homeassistant/button/k/brew_lungo/config"]
    assert "stat_t" not in btn and btn["cmd_t"] == "b/cmd/brew"
    assert out["homeassistant/sensor/k/state/config"]["stat_t"] == "b/state"


def test_flatten_state():
    f = D.flatten_state(make_state("brewing", water_tank_empty=True), make_usage(today=4))
    assert f["brewing"] and f["water_tank_empty"] and f["cups_today"] == 4 and f["firmware"] == "5.1"
    assert D.flatten_state(make_state(connected=False), None)["state"] == "disconnected"


def make_bridge(hub: FakeHub, brew_buttons=True):
    mq = FakeMqtt()
    return mq, Bridge(mq, HubClient("http://hub", transport=hub.transport), "Kitchen Pi", brew_buttons=brew_buttons)


def test_bridge_publishes_retained_state_and_discovery_once():
    hub = FakeHub()
    mq, br = make_bridge(hub)
    br.on_connected()
    assert mq.pub["nespresso_hub/kitchen_pi/availability"] == ("online", True)
    assert "nespresso_hub/kitchen_pi/cmd/#" in mq.subs and "homeassistant/status" in mq.subs

    async def go():
        await br.on_event("state", make_state())
        await br.on_event("usage", make_usage(today=7))
    asyncio.run(go())
    assert mq.json("nespresso_hub/kitchen_pi/state")["cups_today"] == 7
    assert mq.pub["nespresso_hub/kitchen_pi/machine_availability"] == ("online", True)
    disc = "homeassistant/device/kitchen_pi/config"
    assert mq.pub[disc][1] is True
    del mq.pub[disc]
    asyncio.run(br.on_event("state", make_state("brewing")))
    assert disc not in mq.pub                                 # unchanged capabilities: no re-announce
    asyncio.run(br.on_message("homeassistant/status", "online"))
    assert disc in mq.pub                                     # HA restarted: re-announce


def test_bridge_brew_command_with_interlocks():
    hub = FakeHub()
    mq, br = make_bridge(hub)
    last = "nespresso_hub/kitchen_pi/last_command"

    async def press(state, recipe="espresso"):
        await br.on_event("state", state)
        await br.on_message("nespresso_hub/kitchen_pi/cmd/brew", recipe)
        return mq.json(last)

    assert asyncio.run(press(make_state()))["ok"] is True
    assert [r.url.path for r in hub.requests] == ["/api/brew"]
    r = asyncio.run(press(make_state(water_tank_empty=True)))
    assert r["ok"] is False and "Water tank empty" in r["error"]
    assert asyncio.run(press(make_state("brewing")))["ok"] is False
    assert "unknown recipe" in asyncio.run(press(make_state(), "mocha"))["error"]
    assert "does not accept" in asyncio.run(press(make_state(caps=POP_CAPS)))["error"]
    assert len(hub.requests) == 1
    asyncio.run(br.on_message("nespresso_hub/kitchen_pi/cmd/stop", "stop"))
    assert hub.requests[-1].url.path == "/api/stop"


def test_bridge_brew_disabled_by_default():
    hub = FakeHub()
    mq, br = make_bridge(hub, brew_buttons=False)
    asyncio.run(br.on_event("state", make_state()))
    asyncio.run(br.on_message("nespresso_hub/kitchen_pi/cmd/brew", "espresso"))
    assert mq.json("nespresso_hub/kitchen_pi/last_command")["ok"] is False and not hub.requests


def test_bridge_run_consumes_stream():
    hub = FakeHub(stream_events=[("state", make_state()), ("usage", make_usage(today=2))])
    mq, br = make_bridge(hub)
    asyncio.run(br.run(asyncio.Queue(), max_reconnects=0))
    assert mq.json("nespresso_hub/kitchen_pi/state")["cups_today"] == 2
