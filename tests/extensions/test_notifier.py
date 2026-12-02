import asyncio
import json
from datetime import datetime

import httpx
import pytest

from extensions.common.events import HubEvent
from extensions.common.hubclient import HubClient
from extensions.notifier import backends as B
from extensions.notifier.__main__ import build_backends, parse_args
from extensions.notifier.policy import Policy, QuietHours
from extensions.notifier.service import Notifier

from hubfakes import FakeHub, make_state


def ts(h, m=0):
    return datetime(2026, 12, 2, h, m).timestamp()


def test_quiet_hours_wrap_midnight():
    q = QuietHours.parse("22:00-07:00")
    assert q.active(datetime(2026, 1, 1, 23, 30)) and q.active(datetime(2026, 1, 1, 6, 59))
    assert not q.active(datetime(2026, 1, 1, 7, 0)) and not q.active(datetime(2026, 1, 1, 12, 0))
    assert QuietHours.parse("") is None
    with pytest.raises(ValueError):
        QuietHours.parse("late")


def test_policy_cooldown_and_rearm_on_clear():
    p = Policy(cooldown_s=600)
    assert p.decide(HubEvent("tank_empty", "t", ts=ts(12))) == "send"
    assert p.decide(HubEvent("tank_empty", "t", ts=ts(12, 5))) == "drop"          # duplicate within cooldown
    assert p.decide(HubEvent("tank_empty_cleared", "c", ts=ts(12, 6))) == "drop"
    assert p.decide(HubEvent("tank_empty", "t", ts=ts(12, 7))) == "send"          # re-armed by the clear
    assert p.decide(HubEvent("brew_started", "b", ts=ts(12, 8))) == "drop"        # not subscribed


def test_quiet_hours_defer_then_digest_and_critical_bypass():
    p = Policy(quiet=QuietHours.parse("22:00-07:00"))
    assert p.decide(HubEvent("tank_empty", "Water tank empty", ts=ts(23), severity="warning")) == "defer"
    assert p.decide(HubEvent("container_full", "Container full", ts=ts(23, 30), severity="warning")) == "defer"
    assert p.decide(HubEvent("machine_error", "Error", ts=ts(23, 40), severity="critical")) == "send"
    assert p.flush_due(datetime(2026, 12, 3, 3, 0)) is None                      # still quiet
    d = p.flush_due(datetime(2026, 12, 3, 7, 1))
    assert d.kind == "digest" and "Water tank empty" in d.message and "Container full" in d.message
    assert p.flush_due(datetime(2026, 12, 3, 7, 2)) is None


def test_quiet_drop_mode():
    p = Policy(quiet=QuietHours.parse("22:00-07:00"), quiet_mode="drop")
    assert p.decide(HubEvent("brew_done", "b", ts=ts(23))) == "drop"
    assert p.held == []


def capture():
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        return httpx.Response(200, json={"ok": True})

    return seen, httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_ntfy_request_shape():
    seen, http = capture()
    asyncio.run(B.Ntfy("my-topic", "https://ntfy.example", token="tk_x", http=http).send(
        HubEvent("tank_empty", "Water tank empty", "refill", "warning")))
    r = seen[0]
    assert str(r.url) == "https://ntfy.example/my-topic"
    assert r.headers["title"] == "Water tank empty" and r.headers["priority"] == "high"
    assert r.headers["authorization"] == "Bearer tk_x" and r.content == b"refill"


def test_telegram_and_pushover_and_webhook_shapes():
    seen, http = capture()
    ev = HubEvent("brew_done", "Coffee is ready", "took 30 s", "info")
    asyncio.run(B.Telegram("123:ABC", "42", http=http, api="https://tg.example").send(ev))
    asyncio.run(B.Pushover("app", "user", http=http, url="https://po.example/1").send(ev))
    asyncio.run(B.Webhook("https://hook.example/x", http=http).send(ev))
    tg, po, wh = seen
    assert tg.url.path == "/bot123:ABC/sendMessage"
    assert json.loads(tg.content)["chat_id"] == "42" and json.loads(tg.content)["disable_notification"]
    assert b"title=Coffee+is+ready" in po.content
    assert json.loads(wh.content)["kind"] == "brew_done"


def test_build_backends_requires_settings():
    with pytest.raises(ValueError):
        build_backends(["ntfy"], env={})
    with pytest.raises(ValueError):
        build_backends(["telegram"], env={"TELEGRAM_BOT_TOKEN": "x"})
    assert [b.name for b in build_backends(["console", "ntfy"], env={"NTFY_TOPIC": "t"})] == ["console", "ntfy"]


def test_args_from_env(monkeypatch):
    monkeypatch.setenv("NOTIFY_BACKENDS", "ntfy telegram")
    monkeypatch.setenv("NOTIFY_QUIET_HOURS", "23:00-06:30")
    a = parse_args([])
    assert a.backend == ["ntfy", "telegram"] and a.quiet_hours == "23:00-06:30"


class Recorder(B.Backend):
    name = "rec"

    def __init__(self):
        self.got = []

    async def send(self, ev):
        self.got.append(ev)


class Broken(B.Backend):
    name = "broken"

    def __init__(self):
        pass

    async def send(self, ev):
        raise RuntimeError("down")


def test_notifier_flow_with_disconnect_grace():
    clock = [ts(12)]
    rec = Recorder()
    n = Notifier([Broken(), rec], Policy(), disconnect_grace_s=120, clock=lambda: clock[0])

    async def go():
        await n.on_state(make_state())
        clock[0] += 1
        await n.on_state(make_state("brewing"))
        clock[0] += 20
        await n.on_state(make_state("ready"))                 # brew_done
        clock[0] += 1
        await n.on_state(make_state(connected=False))         # pending, not sent yet
        clock[0] += 60
        await n.tick()
        await n.on_state(make_state())                         # back before grace -> nothing
        clock[0] += 200
        await n.tick()
        await n.on_state(make_state(connected=False))
        clock[0] += 121
        await n.tick()                                         # lasted past grace -> sent

    asyncio.run(go())
    assert [e.kind for e in rec.got] == ["brew_done", "hub_disconnected"]
    assert "120 s" in rec.got[1].message


def test_notifier_run_against_mock_stream():
    hub = FakeHub(stream_events=[("state", make_state()), ("state", make_state(water_tank_empty=True))])
    rec = Recorder()
    n = Notifier([rec], Policy())
    asyncio.run(n.run(HubClient("http://hub", transport=hub.transport), max_reconnects=0))
    assert [e.kind for e in rec.got] == ["tank_empty"]
