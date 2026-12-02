"""Capsule inventory + caffeine + cost tracker.

    python -m extensions.inventory add house 50 --price 0.62 --caffeine 65 --low-at 10
    python -m extensions.inventory map lungo vertuo_melozio          # recipe -> capsule type
    python -m extensions.inventory follow --hub http://localhost:8077 [--notify ntfy]
    python -m extensions.inventory status

Env: NESPRESSO_HUB_URL  INVENTORY_DB  INVENTORY_CAFFEINE_LIMIT_MG  INVENTORY_LEAD_DAYS
     plus the notifier's backend variables (NTFY_TOPIC, TELEGRAM_*, ...) for --notify.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os

from ..common.hubclient import HubClient
from .service import InventoryFollower
from .tracker import Inventory


def parse_args(argv=None):
    env = os.environ.get
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=env("INVENTORY_DB", os.path.expanduser("~/.nespresso_hub/inventory.db")))
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="add capsules (negative count removes)")
    a.add_argument("capsule")
    a.add_argument("count", type=int)
    a.add_argument("--price", type=float)
    a.add_argument("--caffeine", type=float, help="mg per cup for this capsule")
    a.add_argument("--low-at", type=int)
    m = sub.add_parser("map", help="which capsule a recipe uses")
    m.add_argument("recipe")
    m.add_argument("capsule")
    sub.add_parser("status")
    f = sub.add_parser("follow")
    f.add_argument("--hub", default=env("NESPRESSO_HUB_URL", "http://localhost:8077"))
    f.add_argument("--notify", action="append", help="notifier backend(s) for alerts (default console)")
    f.add_argument("--caffeine-limit", type=float, default=float(env("INVENTORY_CAFFEINE_LIMIT_MG", "400")))
    f.add_argument("--lead-days", type=int, default=int(env("INVENTORY_LEAD_DAYS", "3")),
                   help="delivery lead time used for the reorder date")
    return ap.parse_args(argv)


def main(argv=None) -> None:
    a = parse_args(argv)
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    inv = Inventory(a.db)
    if a.cmd == "add":
        left = inv.add_stock(a.capsule, a.count, a.price, a.caffeine, a.low_at)
        print(f"{a.capsule}: {left} capsules")
    elif a.cmd == "map":
        inv.map_recipe(a.recipe.lower(), a.capsule)
        print(f"{a.recipe} -> {a.capsule}")
    elif a.cmd == "status":
        print(json.dumps(inv.report(), indent=2))
    elif a.cmd == "follow":
        from ..notifier.__main__ import build_backends

        follower = InventoryFollower(inv, build_backends(a.notify or ["console"]), a.caffeine_limit or None,
                                     a.lead_days)
        try:
            asyncio.run(follower.run(HubClient(a.hub)))
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
