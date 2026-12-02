"""Prometheus exporter sidecar: follows the hub's SSE stream, serves /metrics.

    python -m extensions.metrics --hub http://localhost:8077 --port 9877
    curl localhost:9877/metrics

Env: NESPRESSO_HUB_URL  METRICS_HOST  METRICS_PORT
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import Response

from ..common.hubclient import HubClient
from .render import CONTENT_TYPE, render


class Exporter:
    def __init__(self, client: HubClient):
        self.client = client
        self.state: dict | None = None
        self.usage: dict | None = None
        self.last_event: float | None = None
        self.events = 0

    async def follow(self, max_reconnects: int | None = None) -> None:
        async for kind, data in self.client.stream(max_reconnects=max_reconnects):
            self.events += 1
            self.last_event = time.time()
            if kind == "state":
                self.state = data
            elif kind == "usage":
                self.usage = data

    def text(self) -> str:
        fresh = self.last_event is not None and time.time() - self.last_event < 60
        return render(self.state, self.usage, {
            "nespresso_exporter_stream_events": self.events,
            # the hub pings every 15 s, but pings are SSE comments; staleness here means no data
            "nespresso_exporter_has_data": int(self.state is not None),
            "nespresso_exporter_recent_event": int(fresh),
        })


def create_app(exporter: Exporter, follow: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(exporter.follow()) if follow else None
        yield
        if task:
            task.cancel()

    app = FastAPI(title="Nespresso exporter", lifespan=lifespan)

    @app.get("/metrics")
    async def metrics():
        return Response(exporter.text(), media_type=CONTENT_TYPE)

    @app.get("/healthz")
    async def healthz():
        return {"ok": True, "has_data": exporter.state is not None}

    return app


def main(argv=None) -> None:
    env = os.environ.get
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hub", default=env("NESPRESSO_HUB_URL", "http://localhost:8077"))
    ap.add_argument("--host", default=env("METRICS_HOST", "0.0.0.0"))
    ap.add_argument("--port", type=int, default=int(env("METRICS_PORT", "9877")))
    a = ap.parse_args(argv)
    logging.basicConfig(level=env("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    import uvicorn

    uvicorn.run(create_app(Exporter(HubClient(a.hub))), host=a.host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
