import asyncio
from datetime import datetime

from extensions.inventory.service import InventoryFollower
from extensions.inventory.tracker import Inventory

from hubfakes import make_usage


def at(h, m=0, day=2):
    return datetime(2026, 12, day, h, m).timestamp()


def test_consume_stock_caffeine_cost_and_idempotency(tmp_path):
    inv = Inventory(tmp_path / "inv.db")
    inv.add_stock("house", 12, price=0.6, caffeine_mg=65, low_at=10)
    inv.add_stock("decaf", 5, price=0.7, caffeine_mg=2)
    inv.map_recipe("lungo", "decaf")
    c1 = inv.consume(at(7), "espresso")
    assert (c1.capsule, c1.stock_left, c1.caffeine_mg, c1.cost, c1.low) == ("house", 11, 65, 0.6, False)
    assert inv.consume(at(7), "espresso") is None                       # replay of the same brew
    c2 = inv.consume(at(8), "hot_water")
    assert c2.capsule is None and c2.caffeine_mg == 0 and c2.cost == 0
    assert inv.consume(at(9), "lungo").capsule == "decaf"
    assert inv.consume(at(10), "espresso").low is True                   # 10 left == low_at
    rep = inv.report(now=at(12))
    stock = {s["capsule"]: s for s in rep["stock"]}
    assert stock["house"]["count"] == 10 and stock["house"]["low"]
    assert rep["caffeine_mg_today"] == 132 and rep["cups_today"] == 4
    assert rep["cost_today"] == 1.9


def test_unknown_capsule_uses_default_caffeine(tmp_path):
    inv = Inventory(tmp_path / "inv.db")
    c = inv.consume(at(7), "lungo")                                       # no stock row at all
    assert c.capsule == "house" and c.stock_left is None and c.caffeine_mg == 90


def test_reorder_prediction(tmp_path):
    inv = Inventory(tmp_path / "inv.db")
    inv.set("tracking_since", at(0, day=1) - 13 * 86400)
    inv.add_stock("house", 50)
    for d in range(14):                                                   # 2 cups/day for 14 days
        for h in (7, 13):
            inv.consume(at(h) - d * 86400, "espresso")
    s = inv.report(now=at(23), lead_days=3)["stock"][0]
    assert s["count"] == 22 and s["per_day"] == 2.0 and s["days_left"] == 11.0
    assert s["reorder_by"] == "2026-12-10"


def test_follower_baseline_then_alerts_once(tmp_path):
    inv = Inventory(tmp_path / "inv.db")
    inv.add_stock("house", 3, caffeine_mg=150, low_at=1)
    f = InventoryFollower(inv, caffeine_limit_mg=400)

    async def go():
        first = await f.on_usage(make_usage(last_brew_ts=at(6), recent=[{"ts": at(6), "kind": "brew",
                                                                         "detail": "espresso"}]))
        assert first == []                                                # baseline: history not charged
        brews = [{"ts": at(7), "kind": "brew", "detail": "espresso"},
                 {"ts": at(7, 30), "kind": "tank_empty", "detail": None},
                 {"ts": at(8), "kind": "brew", "detail": "lungo"}]
        applied = await f.on_usage(make_usage(recent=brews[::-1]))
        again = await f.on_usage(make_usage(recent=brews[::-1]))          # same payload replayed
        third = await f.on_usage(make_usage(recent=[{"ts": at(9), "kind": "brew", "detail": "espresso"}]))
        return applied, again, third

    applied, again, third = asyncio.run(go())
    assert [c.recipe for c in applied] == ["espresso", "lungo"] and again == [] and len(third) == 1
    kinds = [a.kind for a in f.alerts]
    assert kinds.count("stock_low") == 1 and kinds.count("caffeine_limit") == 1
    assert "1 left" in f.alerts[0].message
