import asyncio
from datetime import datetime, timedelta

import pytest

from extensions.common.hubclient import HubClient
from extensions.scheduler.__main__ import parse_args
from extensions.scheduler.schedule import Entry, all_transient, due_entries, parse_days, safety_problems
from extensions.scheduler.service import Scheduler

from hubfakes import FakeHub, make_state

POP = {"name": "Vertuo Pop", "brew_over_ble": False, "recipes": []}


def test_parse_entries_and_days():
    e = Entry.parse("07:05@mon-fri=lungo:high")
    assert (e.hour, e.minute, e.recipe, e.temperature) == (7, 5, "lungo", "high")
    assert e.days == frozenset(range(5))
    assert Entry.parse("6:30=espresso").days == frozenset(range(7))
    assert parse_days("fri-mon") == frozenset({4, 5, 6, 0})
    assert parse_days("weekends") == frozenset({5, 6})
    for bad in ("7am=espresso", "25:00=espresso", "07:00"):
        with pytest.raises(ValueError):
            Entry.parse(bad)


def test_due_entries_window():
    e = Entry.parse("07:00@weekdays=espresso")
    wed = datetime(2026, 12, 2, 7, 1)                       # a Wednesday
    assert due_entries([e], {}, wed) == [(e, "due")]
    assert due_entries([e], {e.key: "2026-12-02"}, wed) == []
    assert due_entries([e], {}, datetime(2026, 12, 2, 6, 59)) == []
    assert due_entries([e], {}, datetime(2026, 12, 2, 7, 10)) == [(e, "missed")]
    assert due_entries([e], {}, datetime(2026, 12, 5, 7, 1)) == []          # Saturday


def test_safety_problems():
    now = 100_000.0
    ok = safety_problems(make_state(), "espresso", armed_at=now - 60, now=now)
    assert ok == []
    assert "not armed" in safety_problems(make_state(), "espresso", None, now)[0]
    assert "arm expired" in safety_problems(make_state(), "espresso", now - 15 * 3600, now)[0]
    assert any("does not accept" in p for p in safety_problems(make_state(caps=POP), "espresso", now, now))
    assert any("Water tank" in p for p in safety_problems(make_state(water_tank_empty=True), "espresso", now, now))
    assert any("slider" in p for p in safety_problems(make_state(slider_closed=False), "espresso", now, now))
    assert any("not supported" in p for p in safety_problems(make_state(), "mocha", now, now))
    assert safety_problems(None, "espresso", now, now) == ["hub unreachable"]
    assert all_transient(safety_problems(make_state("heating_up"), "espresso", now, now))
    assert not all_transient(safety_problems(make_state("heating_up"), "espresso", None, now))


def sched(tmp_path, hub, clock, **kw):
    return Scheduler(HubClient("http://hub", transport=hub.transport), [Entry.parse("07:00=espresso")],
                     tmp_path / "s.json", clock=lambda: clock[0], **kw)


def t(h, m=0, s=0):
    return datetime(2026, 12, 2, h, m, s).timestamp()


def test_brews_once_and_consumes_the_arm(tmp_path):
    hub, clock = FakeHub(), [t(6)]
    s = sched(tmp_path, hub, clock)
    s.arm()
    clock[0] = t(7, 0, 5)
    assert [r["result"] for r in asyncio.run(s.tick())] == ["brewed"]
    assert [r.url.path for r in hub.requests if r.method == "POST"] == ["/api/brew"]
    assert s.status()["armed"] is False
    clock[0] = t(7, 0, 15)
    assert asyncio.run(s.tick()) == []                       # already handled today


def test_unarmed_is_skipped_without_brewing(tmp_path):
    hub, clock = FakeHub(), [t(7, 0, 5)]
    s = sched(tmp_path, hub, clock)
    r = asyncio.run(s.tick())
    assert r[0]["result"] == "skipped" and "not armed" in r[0]["why"][0]
    assert not [x for x in hub.requests if x.method == "POST"]


def test_waits_through_transient_busy_state_then_brews(tmp_path):
    hub, clock = FakeHub(state=make_state("brewing")), [t(6)]
    s = sched(tmp_path, hub, clock)
    s.arm()
    clock[0] = t(7, 0, 5)
    assert asyncio.run(s.tick()) == []                       # busy: retry later, not yet a skip
    hub.state = make_state("ready")
    clock[0] = t(7, 1)
    assert [r["result"] for r in asyncio.run(s.tick())] == ["brewed"]


def test_busy_for_whole_window_is_reported_as_skipped(tmp_path):
    hub, clock = FakeHub(state=make_state("heating_up")), [t(6)]
    s = sched(tmp_path, hub, clock, grace=timedelta(minutes=3))
    s.arm()
    clock[0] = t(7, 0, 5)
    asyncio.run(s.tick())
    clock[0] = t(7, 4)
    r = asyncio.run(s.tick())
    assert r[0]["result"] == "skipped" and "heating_up" in r[0]["why"][0]


def test_dry_run_never_posts(tmp_path):
    hub, clock = FakeHub(), [t(6)]
    s = sched(tmp_path, hub, clock, dry_run=True)
    s.arm()
    clock[0] = t(7, 0, 5)
    assert asyncio.run(s.tick())[0]["result"] == "dry_run"
    assert not [x for x in hub.requests if x.method == "POST"]


def test_cli_refuses_unarmed_mode_without_ack():
    with pytest.raises(SystemExit):
        parse_args(["run", "--at", "07:00=espresso", "--no-arm-required"])
    a = parse_args(["run", "--at", "07:00=espresso", "--no-arm-required", "--i-have-a-cup-sensor"])
    assert a.no_arm_required
