"""PIN / token protection for the hub on a shared LAN.

Today anyone on the Wi-Fi can POST /api/brew. This pure-ASGI middleware (so the
SSE stream is not buffered) requires a credential for protected requests:

  * `Authorization: Bearer <token>`      - sidecars, Home Assistant, scripts
  * a signed session cookie from /login  - phones: enter the PIN once, stay logged in
  * `?token=<token>` on GET requests     - optional, for a kiosk URL (off by default)

Modes: `writes` (default) protects every non-GET request under /api, so the
read-only /kiosk wall display keeps working with no login; `all` protects
everything except /healthz and /login.

Hook into the hub (one line in nespresso_hub/server.py `create_app`, before `return app`):

    from extensions.lan_auth import install; install(app)     # no-op unless a PIN or token is set
"""
from __future__ import annotations

import hashlib
import hmac
import html
import ipaddress
import json
import os
import time
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from urllib.parse import parse_qs

COOKIE = "nh_session"
OPEN_PATHS = ("/healthz", "/login", "/logout")


@dataclass
class AuthConfig:
    tokens: tuple[str, ...] = ()
    pin: str | None = None
    mode: str = "writes"                    # writes | all
    session_days: float = 30
    allow_query_token: bool = False
    trusted_networks: tuple[str, ...] = ()  # e.g. ("127.0.0.1/32",) to exempt local sidecars
    max_failures: int = 5
    lockout_s: float = 300
    secret: bytes = b""

    def __post_init__(self):
        if self.mode not in ("writes", "all"):
            raise ValueError("mode must be 'writes' or 'all'")
        if self.pin is not None and not (self.pin.isdigit() and 4 <= len(self.pin) <= 12):
            raise ValueError("PIN must be 4-12 digits")
        if not self.secret:
            # stable across restarts; changing the PIN or tokens logs everyone out
            self.secret = hashlib.sha256(("nh|" + (self.pin or "") + "|" + "|".join(self.tokens)).encode()).digest()

    @property
    def enabled(self) -> bool:
        return bool(self.tokens or self.pin)

    @classmethod
    def from_env(cls, env=os.environ) -> "AuthConfig":
        tokens = tuple(t for t in env.get("NESPRESSO_HUB_TOKENS", env.get("NESPRESSO_HUB_TOKEN", "")).split() if t)
        nets = tuple(n for n in env.get("NESPRESSO_HUB_TRUSTED_NETWORKS", "").split() if n)
        secret = env.get("NESPRESSO_HUB_SECRET", "").encode()
        return cls(tokens=tokens, pin=env.get("NESPRESSO_HUB_PIN") or None,
                   mode=env.get("NESPRESSO_HUB_AUTH_MODE", "writes"),
                   allow_query_token=env.get("NESPRESSO_HUB_QUERY_TOKEN", "") in ("1", "true", "yes"),
                   trusted_networks=nets, secret=secret)


@dataclass
class _Failures:
    counts: dict[str, list[float]] = field(default_factory=dict)

    def locked(self, ip: str, cfg: AuthConfig, now: float) -> bool:
        recent = [t for t in self.counts.get(ip, []) if now - t < cfg.lockout_s]
        self.counts[ip] = recent
        return len(recent) >= cfg.max_failures

    def add(self, ip: str, now: float) -> None:
        self.counts.setdefault(ip, []).append(now)

    def reset(self, ip: str) -> None:
        self.counts.pop(ip, None)


def make_session(cfg: AuthConfig, now: float | None = None) -> str:
    exp = int((now or time.time()) + cfg.session_days * 86400)
    sig = hmac.new(cfg.secret, str(exp).encode(), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def check_session(cfg: AuthConfig, value: str | None, now: float | None = None) -> bool:
    if not value or "." not in value:
        return False
    exp, sig = value.split(".", 1)
    if not exp.isdigit() or int(exp) < (now or time.time()):
        return False
    good = hmac.new(cfg.secret, exp.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(good, sig)


LOGIN_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Nespresso Hub login</title>
<style>body{{font-family:system-ui,sans-serif;display:grid;place-items:center;min-height:100vh;margin:0;
background:#f6f1eb;color:#2b1d14}}form{{background:#fff;padding:24px;border-radius:12px;max-width:320px;width:90%}}
input,button{{font-size:1.4rem;width:100%;box-sizing:border-box;margin-top:12px;padding:10px}}
p.err{{color:#b00020}}@media(prefers-color-scheme:dark){{body{{background:#1b1410;color:#f3e9e0}}
form{{background:#2a201a}}}}</style></head><body><form method="post" action="/login">
<h1>Nespresso Hub</h1><label for="pin">PIN</label>
<input id="pin" name="pin" type="password" inputmode="numeric" autocomplete="current-password" autofocus>
<input type="hidden" name="next" value="{next}"><button type="submit">Unlock</button>{error}</form></body></html>"""


class LanAuthMiddleware:
    def __init__(self, app, config: AuthConfig | None = None, clock=time.time):
        self.app = app
        self.cfg = config or AuthConfig.from_env()
        self.clock = clock
        self.failures = _Failures()
        self._nets = [ipaddress.ip_network(n, strict=False) for n in self.cfg.trusted_networks]

    # ------------------------------------------------------------- helpers
    def _protected(self, method: str, path: str) -> bool:
        if path in OPEN_PATHS:
            return False
        if self.cfg.mode == "all":
            return True
        return path.startswith("/api/") and method not in ("GET", "HEAD", "OPTIONS")

    def _trusted(self, ip: str) -> bool:
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return False
        return any(a in n for n in self._nets)

    def _token_ok(self, presented: str | None) -> bool:
        if not presented:
            return False
        return any(hmac.compare_digest(presented.encode(), t.encode()) for t in self.cfg.tokens)

    def _authorized(self, scope, headers: dict[str, str]) -> bool:
        auth = headers.get("authorization", "")
        if auth.lower().startswith("bearer ") and self._token_ok(auth[7:].strip()):
            return True
        if self.cfg.pin:
            c = SimpleCookie()
            try:
                c.load(headers.get("cookie", ""))
            except Exception:
                pass
            if COOKIE in c and check_session(self.cfg, c[COOKIE].value, self.clock()):
                return True
        if self.cfg.allow_query_token and scope["method"] == "GET":
            q = parse_qs(scope.get("query_string", b"").decode())
            if self._token_ok((q.get("token") or [None])[0]):
                return True
        return False

    def _cross_site(self, headers: dict[str, str]) -> bool:
        """Cookie-authenticated writes must come from the hub's own pages (CSRF)."""
        origin = headers.get("origin")
        if not origin or origin == "null":
            return origin == "null"
        host = headers.get("host", "")
        return origin.split("://", 1)[-1] != host

    @staticmethod
    async def _send(send, status: int, body: bytes, ctype: str = "application/json", extra=()):
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", ctype.encode()), (b"cache-control", b"no-store"), *extra]})
        await send({"type": "http.response.body", "body": body})

    async def _login(self, scope, receive, send, ip: str):
        if scope["method"] == "GET":
            nxt = parse_qs(scope.get("query_string", b"").decode()).get("next", ["/"])[0]
            page = LOGIN_PAGE.format(next=html.escape(nxt), error="")
            return await self._send(send, 200, page.encode(), "text/html; charset=utf-8")
        body = b""
        while True:
            msg = await receive()
            body += msg.get("body", b"")
            if not msg.get("more_body"):
                break
        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        if headers.get("content-type", "").startswith("application/json"):
            try:
                data = json.loads(body or b"{}")
            except ValueError:
                data = {}
            pin, nxt, is_json = str(data.get("pin", "")), "/", True
        else:
            form = parse_qs(body.decode())
            pin, nxt, is_json = (form.get("pin") or [""])[0], (form.get("next") or ["/"])[0], False
        if not nxt.startswith("/") or nxt.startswith("//"):
            nxt = "/"   # no open redirects
        now = self.clock()
        if self.failures.locked(ip, self.cfg, now):
            return await self._send(send, 429, b'{"detail":"too many attempts; try again later"}')
        if not self.cfg.pin or not hmac.compare_digest(pin.encode(), self.cfg.pin.encode()):
            self.failures.add(ip, now)
            if is_json:
                return await self._send(send, 401, b'{"detail":"wrong PIN"}')
            page = LOGIN_PAGE.format(next=html.escape(nxt), error='<p class="err">Wrong PIN</p>')
            return await self._send(send, 401, page.encode(), "text/html; charset=utf-8")
        self.failures.reset(ip)
        cookie = (f"{COOKIE}={make_session(self.cfg, now)}; Path=/; HttpOnly; SameSite=Strict; "
                  f"Max-Age={int(self.cfg.session_days * 86400)}")
        if scope.get("scheme") == "https":
            cookie += "; Secure"
        extra = [(b"set-cookie", cookie.encode())]
        if is_json:
            return await self._send(send, 200, b'{"ok":true}', extra=extra)
        return await self._send(send, 303, b"", "text/plain", extra=extra + [(b"location", nxt.encode())])

    # ---------------------------------------------------------------- ASGI
    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not self.cfg.enabled:
            return await self.app(scope, receive, send)
        path, method = scope["path"], scope["method"]
        ip = (scope.get("client") or ("", 0))[0]
        if path == "/login" and self.cfg.pin:
            return await self._login(scope, receive, send, ip)
        if path == "/logout":
            return await self._send(send, 303, b"", "text/plain", extra=[
                (b"set-cookie", f"{COOKIE}=; Path=/; Max-Age=0".encode()), (b"location", b"/login")])
        if not self._protected(method, path) or self._trusted(ip):
            return await self.app(scope, receive, send)
        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        now = self.clock()
        if self.failures.locked(ip, self.cfg, now):
            return await self._send(send, 429, b'{"detail":"too many failed attempts; try again later"}')
        if self._authorized(scope, headers):
            bearer = headers.get("authorization", "").lower().startswith("bearer ")
            if not bearer and method not in ("GET", "HEAD") and self._cross_site(headers):
                return await self._send(send, 403, b'{"detail":"cross-site request refused"}')
            return await self.app(scope, receive, send)
        if headers.get("authorization"):
            self.failures.add(ip, now)
        if method == "GET" and "text/html" in headers.get("accept", "") and self.cfg.pin:
            return await self._send(send, 303, b"", "text/plain", extra=[(b"location", f"/login?next={path}".encode())])
        return await self._send(send, 401, b'{"detail":"authentication required: log in at /login or send a Bearer token"}',
                                extra=[(b"www-authenticate", b'Bearer realm="nespresso-hub"')])


def install(app, config: AuthConfig | None = None):
    """Add the middleware to a FastAPI/Starlette app if a PIN or token is configured."""
    cfg = config or AuthConfig.from_env()
    if cfg.enabled:
        app.add_middleware(LanAuthMiddleware, config=cfg)
    return cfg
