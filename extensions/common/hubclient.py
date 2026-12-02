"""Small async client for the hub's public API.

    client = HubClient("http://localhost:8077", token=None)
    async for event, data in client.stream():      # ("state", {...}) / ("usage", {...})
        ...

`stream()` reconnects forever with exponential backoff (1 s .. 60 s), so a
sidecar survives hub restarts. Everything else is a thin wrapper over httpx.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
from typing import AsyncIterator, Iterable

import httpx

log = logging.getLogger("extensions.hub")


def parse_sse(lines: Iterable[str]) -> Iterable[tuple[str, str]]:
    """Turn raw SSE lines into (event, data) pairs. Comments and `retry:` are skipped."""
    event, data = "message", []
    for raw in lines:
        line = raw.rstrip("\r\n")
        if line == "":
            if data:
                yield event, "\n".join(data)
            event, data = "message", []
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if field == "event":
            event = value
        elif field == "data":
            data.append(value)
    if data:
        yield event, "\n".join(data)


def backoff_delays(start: float = 1.0, cap: float = 60.0) -> Iterable[float]:
    d = start
    while True:
        yield d * random.uniform(0.8, 1.2)
        d = min(cap, d * 2)


class HubClient:
    def __init__(self, base_url: str | None = None, token: str | None = None,
                 transport: httpx.AsyncBaseTransport | None = None, timeout: float = 10.0):
        self.base_url = (base_url or os.environ.get("NESPRESSO_HUB_URL", "http://localhost:8077")).rstrip("/")
        token = token if token is not None else os.environ.get("NESPRESSO_HUB_TOKEN") or None
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._http = httpx.AsyncClient(base_url=self.base_url, headers=headers, transport=transport,
                                       timeout=timeout)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.aclose()

    async def get_state(self) -> dict:
        r = await self._http.get("/api/state")
        r.raise_for_status()
        return r.json()

    async def get_usage(self, days: int = 30) -> dict:
        r = await self._http.get("/api/usage", params={"days": days})
        r.raise_for_status()
        return r.json()

    async def brew(self, recipe: str, temperature: str = "medium") -> dict:
        r = await self._http.post("/api/brew", json={"recipe": recipe, "temperature": temperature})
        if r.status_code >= 400:
            raise RuntimeError(f"brew rejected ({r.status_code}): {r.text[:200]}")
        return r.json()

    async def stop(self) -> dict:
        r = await self._http.post("/api/stop")
        r.raise_for_status()
        return r.json()

    async def stream_once(self, days: int = 30) -> AsyncIterator[tuple[str, dict]]:
        """One SSE connection; yields until the server closes it."""
        timeout = httpx.Timeout(10.0, read=60.0)  # hub pings every 15 s
        async with self._http.stream("GET", "/api/stream", params={"days": days}, timeout=timeout) as r:
            r.raise_for_status()
            buf: list[str] = []
            async for line in r.aiter_lines():
                buf.append(line)
                if line.strip() == "":
                    for ev, data in parse_sse(buf):
                        try:
                            yield ev, json.loads(data)
                        except ValueError:
                            log.debug("non-JSON SSE data for %s", ev)
                    buf = []

    async def stream(self, days: int = 30, max_reconnects: int | None = None) -> AsyncIterator[tuple[str, dict]]:
        """Reconnecting SSE stream. `max_reconnects=None` retries forever."""
        delays = backoff_delays()
        attempts = 0
        while True:
            try:
                async for item in self.stream_once(days):
                    delays = backoff_delays()  # healthy again: reset backoff
                    yield item
                log.info("hub closed the stream; reconnecting")
            except (httpx.HTTPError, OSError) as e:
                log.warning("hub stream error: %s", e)
            attempts += 1
            if max_reconnects is not None and attempts > max_reconnects:
                return
            await asyncio.sleep(next(delays))
