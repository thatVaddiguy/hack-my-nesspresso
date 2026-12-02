"""Glue: hub SSE stream -> Tracker -> Policy -> backends."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime

from ..common.events import HubEvent, Tracker
from ..common.hubclient import HubClient
from .backends import Backend
from .policy import Policy

log = logging.getLogger("extensions.notifier")


class Notifier:
    def __init__(self, backends: list[Backend], policy: Policy, disconnect_grace_s: float = 120,
                 clock=time.time):
        self.backends = backends
        self.policy = policy
        self.tracker = Tracker()
        self.grace = disconnect_grace_s
        self.clock = clock
        self._pending_disconnect: HubEvent | None = None
        self.sent: list[HubEvent] = []

    async def _deliver(self, ev: HubEvent) -> None:
        self.sent.append(ev)
        for b in self.backends:
            try:
                await b.send(ev)
            except Exception as e:  # one broken backend must not silence the others
                log.warning("%s failed: %s", b.name, e)

    async def handle(self, ev: HubEvent) -> str:
        if ev.kind == "hub_disconnected":
            self._pending_disconnect = ev   # only alert if it lasts (BLE drops are routine)
            return "pending"
        if ev.kind == "hub_connected":
            self._pending_disconnect = None
            self.policy.decide(HubEvent("hub_disconnected_cleared", "", ts=ev.ts))
            return "drop"
        verdict = self.policy.decide(ev)
        if verdict == "send":
            await self._deliver(ev)
        log.info("%s -> %s", ev.kind, verdict)
        return verdict

    async def on_state(self, state: dict) -> None:
        for ev in self.tracker.update(state, now=self.clock()):
            await self.handle(ev)

    async def tick(self) -> None:
        now = self.clock()
        p = self._pending_disconnect
        if p and now - p.ts >= self.grace:
            self._pending_disconnect = None
            p.message = (p.message + " " if p.message else "") + f"(for over {self.grace:.0f} s)"
            if self.policy.decide(p, datetime.fromtimestamp(now)) == "send":
                await self._deliver(p)
        digest = self.policy.flush_due(datetime.fromtimestamp(now))
        if digest:
            await self._deliver(digest)

    async def run(self, client: HubClient, tick_s: float = 10, max_reconnects: int | None = None) -> None:
        async def ticker():
            while True:
                await asyncio.sleep(tick_s)
                await self.tick()

        t = asyncio.create_task(ticker())
        try:
            async for kind, data in client.stream(max_reconnects=max_reconnects):
                if kind == "state":
                    await self.on_state(data)
        finally:
            t.cancel()
