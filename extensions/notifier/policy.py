"""Pure decision logic: which events get sent, held for later, or dropped."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, time as dtime

from ..common.events import HubEvent

DEFAULT_EVENTS = ("tank_empty", "descale_needed", "container_full", "machine_error",
                  "cleaning_needed", "brew_done", "hub_disconnected")


@dataclass(frozen=True)
class QuietHours:
    start: dtime
    end: dtime

    @classmethod
    def parse(cls, spec: str | None) -> "QuietHours | None":
        """'22:00-07:00' (wraps midnight) or '' / None for no quiet hours."""
        if not spec:
            return None
        m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*", spec)
        if not m:
            raise ValueError(f"quiet hours must look like 22:00-07:00, got {spec!r}")
        h1, m1, h2, m2 = map(int, m.groups())
        return cls(dtime(h1, m1), dtime(h2, m2))

    def active(self, when: datetime) -> bool:
        t = when.time()
        if self.start <= self.end:
            return self.start <= t < self.end
        return t >= self.start or t < self.end


@dataclass
class Policy:
    events: tuple[str, ...] = DEFAULT_EVENTS
    cooldown_s: float = 1800          # same kind is not re-sent within this window
    quiet: QuietHours | None = None
    quiet_mode: str = "defer"         # defer: send a digest after quiet hours; drop: discard
    critical_bypasses_quiet: bool = True
    _last_sent: dict[str, float] = field(default_factory=dict)
    held: list[HubEvent] = field(default_factory=list)

    def decide(self, ev: HubEvent, now: datetime | None = None) -> str:
        """Return 'send', 'defer' or 'drop'. 'send' records the event for de-duplication."""
        now = now or datetime.fromtimestamp(ev.ts)
        if ev.kind.endswith("_cleared"):
            # a cleared alert re-arms its kind so the next occurrence is sent immediately
            self._last_sent.pop(ev.kind[: -len("_cleared")], None)
            return "drop"
        if ev.kind not in self.events:
            return "drop"
        last = self._last_sent.get(ev.kind)
        if last is not None and ev.ts - last < self.cooldown_s:
            return "drop"
        if self.quiet and self.quiet.active(now) and not (
                self.critical_bypasses_quiet and ev.severity == "critical"):
            if self.quiet_mode == "defer" and all(h.kind != ev.kind for h in self.held):
                self.held.append(ev)
                return "defer"
            return "drop"
        self._last_sent[ev.kind] = ev.ts
        return "send"

    def flush_due(self, now: datetime) -> HubEvent | None:
        """After quiet hours end, collapse held events into one digest event."""
        if not self.held or (self.quiet and self.quiet.active(now)):
            return None
        held, self.held = self.held, []
        if len(held) == 1:
            return held[0]
        lines = [f"{datetime.fromtimestamp(e.ts):%H:%M} {e.title}" for e in held]
        sev = "warning" if any(e.severity != "info" for e in held) else "info"
        return HubEvent("digest", f"{len(held)} coffee alerts overnight", "\n".join(lines), sev, now.timestamp())
