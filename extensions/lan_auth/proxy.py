"""Auth reverse proxy: put LanAuthMiddleware in front of an unmodified hub.

Use this until the one-line `install(app)` hook lands in core. Bind the hub to
loopback (`HOST=127.0.0.1`) so the proxy is the only way in from the LAN.
Streams responses, so the SSE feed (/api/stream) works through it.
"""
from __future__ import annotations

from contextlib import asynccontextmanager

import httpx
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import StreamingResponse
from starlette.routing import Route

from .middleware import AuthConfig, LanAuthMiddleware

HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
       "transfer-encoding", "upgrade", "host", "content-length"}


def create_proxy(upstream: str, config: AuthConfig, transport: httpx.AsyncBaseTransport | None = None):
    client = httpx.AsyncClient(base_url=upstream.rstrip("/"), transport=transport,
                               timeout=httpx.Timeout(15.0, read=None))

    async def forward(request: Request):
        headers = [(k, v) for k, v in request.headers.items()
                   if k.lower() not in HOP and k.lower() != "authorization"]  # the hub never sees our tokens
        req = client.build_request(request.method, request.url.path, params=request.query_params,
                                   headers=headers, content=await request.body())
        try:
            r = await client.send(req, stream=True)
        except httpx.HTTPError as e:
            from starlette.responses import JSONResponse
            return JSONResponse({"detail": f"hub unreachable: {e}"}, status_code=502)
        out_headers = {k: v for k, v in r.headers.items() if k.lower() not in HOP}
        async def buffered():   # transports that hand back an already-read body (tests, caches)
            yield r.content

        body = r.aiter_raw()
        if r.is_stream_consumed:
            body = buffered()
            out_headers.pop("content-encoding", None)   # r.content is already decoded
        return StreamingResponse(body, status_code=r.status_code, headers=out_headers,
                                 background=BackgroundTask(r.aclose))

    methods = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
    @asynccontextmanager
    async def lifespan(app):
        yield
        await client.aclose()

    app = Starlette(routes=[Route("/{path:path}", forward, methods=methods)], lifespan=lifespan)
    return LanAuthMiddleware(app, config)
