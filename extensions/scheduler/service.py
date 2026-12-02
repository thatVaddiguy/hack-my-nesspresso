"""Scheduler loop: every few seconds, check due entries, run interlocks, brew or skip."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta
from pathlib import Path

from ..common.events import HubEvent
from ..common.hubclient import HubClient
from .schedule import ArmState, Entry, all_transient, due_entries, safety_problems

log = logging.getLogger("extensions.scheduler")


class Scheduler:
    def __init__(self, client: HubClient, entries: list[Entry], state_file: Path, backends: list | None = None,
                 arm_ttl_h: float = 14, require_arm: bool = True, dry_run: bool = False,
                 grace: timedelta = timedelta(minutes=3), clock=time.time):
        self.client, self.entries, self.state_file = client, entries, Path(state_file)
        self.backends = backends or []
        self.arm_ttl_h, self.require_arm, self.dry_run, self.grace = arm_ttl_h, require_arm, dry_run, grace
        self.clock = clock
        self._waiting: dict[str, list[str]] = {}

    def _load(self) -> ArmState:
        return ArmState.load(self.state_file)

    def arm(self) -> ArmState:
        s = self._load()
        s.armed_at = self.clock()
        s.save(self.state_file)
        return s

    def disarm(self) -> ArmState:
        s = self._load()
        s.armed_at = None
        s.save(self.state_file)
        return s

    def status(self) -> dict:
        s = self._load()
        now = self.clock()
        armed = s.armed_at is not None and now - s.armed_at <= self.arm_ttl_h * 3600
        return {"armed": armed, "armed_at": s.armed_at, "require_arm": self.require_arm,
                "entries": [e.key for e in self.entries], "fired": s.fired, "log": s.log[-10:]}

    async def _notify(self, ev: HubEvent) -> None:
        for b in self.backends:
            try:
                await b.send(ev)
            except Exception as e:
                log.warning("%s failed: %s", getattr(b, "name", b), e)

    async def tick(self) -> list[dict]:
        now_ts = self.clock()
        now = datetime.fromtimestamp(now_ts)
        s = self._load()
        results = []
        for entry, status in due_entries(self.entries, s.fired, now, self.grace):
            if status == "missed":
                waited = self._waiting.pop(entry.key, None)
                if waited:   # we were retrying through the window and the machine never became ready
                    rec = {"ts": now_ts, "entry": entry.key, "result": "skipped", "why": waited}
                    await self._notify(HubEvent("schedule_skipped", f"Scheduled {entry.recipe} skipped",
                                                "; ".join(waited), "warning", now_ts))
                else:
                    rec = {"ts": now_ts, "entry": entry.key, "result": "missed",
                           "why": ["scheduler was not running at the scheduled time"]}
            else:
                try:
                    state = await self.client.get_state()
                except Exception as e:
                    state = None
                    log.warning("hub unreachable: %s", e)
                problems = safety_problems(state, entry.recipe, s.armed_at, now_ts, self.arm_ttl_h,
                                           self.require_arm)
                if problems and all_transient(problems) and status == "due":
                    log.debug("%s waiting: %s", entry.key, "; ".join(problems))
                    self._waiting[entry.key] = problems
                    continue   # busy or reconnecting: retry on the next tick until the window closes
                if problems:
                    rec = {"ts": now_ts, "entry": entry.key, "result": "skipped", "why": problems}
                    await self._notify(HubEvent("schedule_skipped", f"Scheduled {entry.recipe} skipped",
                                                "; ".join(problems), "warning", now_ts))
                elif self.dry_run:
                    rec = {"ts": now_ts, "entry": entry.key, "result": "dry_run", "why": []}
                else:
                    try:
                        await self.client.brew(entry.recipe, entry.temperature)
                        s.armed_at = None   # one arm = one brew
                        rec = {"ts": now_ts, "entry": entry.key, "result": "brewed", "why": []}
                        await self._notify(HubEvent("schedule_brewed", f"Scheduled {entry.recipe} started",
                                                    "", "info", now_ts))
                    except Exception as e:
                        rec = {"ts": now_ts, "entry": entry.key, "result": "error", "why": [str(e)]}
            s.fired[entry.key] = now.date().isoformat()
            self._waiting.pop(entry.key, None)
            log.info("%s -> %s %s", rec["entry"], rec["result"], "; ".join(rec["why"]))
            s.log.append(rec)
            results.append(rec)
        if results:
            s.save(self.state_file)
        return results

    async def run(self, every_s: float = 10) -> None:
        while True:
            await self.tick()
            await asyncio.sleep(every_s)
