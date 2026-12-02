"""Drop-in `/metrics` route for the hub itself (no sidecar, no extra process).

Hook (one line in nespresso_hub/server.py `create_app`, before `return app`):

    from extensions.metrics.router import metrics_router; app.include_router(metrics_router(hub))

Reads the in-process `Hub` directly, so it is always current and costs one
SQLite query per scrape (`usage_payload`, the same call the dashboard makes).
"""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import Response

from .render import CONTENT_TYPE, render


def metrics_router(hub, days: int = 30) -> APIRouter:
    r = APIRouter()

    @r.get("/metrics", include_in_schema=False)
    async def metrics():
        return Response(render(hub.state_payload(), hub.usage_payload(days)), media_type=CONTENT_TYPE)

    return r
