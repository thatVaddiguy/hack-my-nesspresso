import asyncio

from extensions.common import HubClient, Tracker, brew_events_from_usage, parse_sse

from hubfakes import FakeHub, make_state, make_usage


def test_parse_sse_skips_comments_and_joins_data():
    lines = ["retry: 3000", "", ": ping 1", "", "event: state", 'data: {"a":', "data: 1}", "",
             "event: usage", "data: {}", ""]
    assert list(parse_sse(lines)) == [("state", '{"a":\n1}'), ("usage", "{}")]


def test_tracker_emits_edges_only():
    t = Tracker()
    assert t.update(make_state(), now=0) == []
    assert [e.kind for e in t.update(make_state("brewing"), now=1)] == ["brew_started"]
    assert t.update(make_state("brewing"), now=2) == []
    done = t.update(make_state("ready"), now=10)
    assert [e.kind for e in done] == ["brew_done"] and done[0].data["duration_s"] == 9
    kinds = [e.kind for e in t.update(make_state(water_tank_empty=True), now=11)]
    assert kinds == ["tank_empty"]
    kinds = [e.kind for e in t.update(make_state(connected=False), now=12)]
    assert "hub_disconnected" in kinds and "tank_empty_cleared" in kinds


def test_tracker_reports_already_active_alerts_on_first_payload():
    kinds = [e.kind for e in Tracker().update(make_state(descaling_needed=True))]
    assert kinds == ["descale_needed"]


def test_brew_events_from_usage_filters_and_sorts():
    u = make_usage(recent=[{"ts": 30, "kind": "brew", "detail": "lungo"},
                           {"ts": 25, "kind": "tank_empty", "detail": None},
                           {"ts": 20, "kind": "brew", "detail": "espresso"},
                           {"ts": 5, "kind": "brew", "detail": "old"}])
    assert [r["ts"] for r in brew_events_from_usage(u, after_ts=10)] == [20, 30]


def test_client_stream_once_and_rest_calls():
    hub = FakeHub(stream_events=[("state", make_state()), ("usage", make_usage())])

    async def go():
        async with HubClient("http://hub", token="t0k", transport=hub.transport) as c:
            got = [(k, d) async for k, d in c.stream_once()]
            st = await c.get_state()
            res = await c.brew("espresso")
            return got, st, res

    got, st, res = asyncio.run(go())
    assert [k for k, _ in got] == ["state", "usage"]
    assert st["connected"] is True and res["simulated"] is True
    assert all(r.headers["authorization"] == "Bearer t0k" for r in hub.requests)


def test_client_stream_reconnects_then_gives_up(monkeypatch):
    hub = FakeHub(stream_events=[("state", make_state())])

    async def no_sleep(_):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    async def go():
        c = HubClient("http://hub", transport=hub.transport)
        return [k async for k, _ in c.stream(max_reconnects=2)]

    assert asyncio.run(go()) == ["state", "state", "state"]
