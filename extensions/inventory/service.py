"""Follow the hub and apply each new brew to the inventory; raise low-stock / caffeine alerts."""
from __future__ import annotations

import logging
from datetime import datetime

from ..common.events import HubEvent, brew_events_from_usage
from ..common.hubclient import HubClient
from .tracker import Inventory

log = logging.getLogger("extensions.inventory")


class InventoryFollower:
    def __init__(self, inv: Inventory, backends: list | None = None, caffeine_limit_mg: float | None = 400,
                 lead_days: int = 3):
        self.inv, self.backends = inv, backends or []
        self.caffeine_limit = caffeine_limit_mg
        self.lead_days = lead_days
        self.alerts: list[HubEvent] = []

    async def _alert(self, ev: HubEvent) -> None:
        self.alerts.append(ev)
        for b in self.backends:
            try:
                await b.send(ev)
            except Exception as e:
                log.warning("%s failed: %s", getattr(b, "name", b), e)

    async def on_usage(self, usage: dict) -> list:
        last = self.inv.get("last_brew_ts")
        if last is None:
            # first run: start counting from now, don't charge the whole history to today's stock
            self.inv.set("last_brew_ts", usage.get("last_brew_ts") or 0)
            log.info("inventory starts tracking after brew ts=%s", usage.get("last_brew_ts"))
            return []
        applied = []
        for row in brew_events_from_usage(usage, float(last)):
            c = self.inv.consume(row["ts"], row.get("detail"))
            self.inv.set("last_brew_ts", row["ts"])
            if not c:
                continue
            applied.append(c)
            log.info("brew %s -> capsule %s (left: %s), +%.0f mg caffeine", c.recipe, c.capsule,
                     c.stock_left, c.caffeine_mg)
            await self._check_alerts(c)
        return applied

    async def _check_alerts(self, c) -> None:
        if c.low and c.capsule:
            key = f"low_alerted:{c.capsule}"
            if self.inv.get(key) != "1":
                self.inv.set(key, "1")
                rep = {s["capsule"]: s for s in self.inv.report(lead_days=self.lead_days)["stock"]}
                s = rep.get(c.capsule, {})
                when = f"; reorder by {s['reorder_by']}" if s.get("reorder_by") else ""
                await self._alert(HubEvent("stock_low", f"Low on {c.capsule} capsules",
                                           f"{c.stock_left} left (~{s.get('days_left', '?')} days){when}",
                                           "warning", c.ts, {"capsule": c.capsule, "left": c.stock_left}))
        if c.capsule and c.stock_left is not None and c.stock_left > 0 and not c.low:
            self.inv.set(f"low_alerted:{c.capsule}", "0")
        if self.caffeine_limit:
            today = datetime.fromtimestamp(c.ts).date().isoformat()
            mg = self.inv.report(now=c.ts)["caffeine_mg_today"]
            if mg >= self.caffeine_limit and self.inv.get("caffeine_alerted") != today:
                self.inv.set("caffeine_alerted", today)
                await self._alert(HubEvent("caffeine_limit", "Caffeine limit reached",
                                           f"~{mg:.0f} mg today (limit {self.caffeine_limit:.0f} mg, estimate)",
                                           "info", c.ts, {"mg": mg}))

    async def run(self, client: HubClient, max_reconnects: int | None = None) -> None:
        async for kind, data in client.stream(max_reconnects=max_reconnects):
            if kind == "usage":
                await self.on_usage(data)
