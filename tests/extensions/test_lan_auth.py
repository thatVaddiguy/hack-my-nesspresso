import asyncio
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from extensions.lan_auth import AuthConfig, LanAuthMiddleware, install
from extensions.lan_auth.middleware import check_session, make_session
from extensions.lan_auth.proxy import create_proxy
from nespresso_hub.server import Hub, create_app
from nespresso_hub.simulator import SimulatedMachine
from nespresso_hub.store import Store

from hubfakes import FakeHub

TOKEN = "unit-test-token"


def plain_app():
    app = FastAPI()

    @app.get("/api/state")
    async def state():
        return {"ok": True}

    @app.post("/api/brew")
    async def brew():
        return {"brewed": True}

    @app.get("/kiosk")
    async def kiosk():
        return {"page": "kiosk"}

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    return app


def client(cfg: AuthConfig, clock=None):
    app = plain_app()
    app.add_middleware(LanAuthMiddleware, config=cfg, **({"clock": clock} if clock else {}))
    return TestClient(app, base_url="http://hub.local")


def test_config_validation_and_env():
    with pytest.raises(ValueError):
        AuthConfig(pin="12")
    with pytest.raises(ValueError):
        AuthConfig(mode="some")
    cfg = AuthConfig.from_env({"NESPRESSO_HUB_TOKEN": "a b", "NESPRESSO_HUB_PIN": "4821",
                               "NESPRESSO_HUB_TRUSTED_NETWORKS": "127.0.0.1/32"})
    assert cfg.tokens == ("a", "b") and cfg.pin == "4821" and cfg.enabled
    assert not AuthConfig.from_env({}).enabled


def test_session_signature_and_expiry():
    cfg = AuthConfig(pin="4821")
    s = make_session(cfg, now=1000)
    assert check_session(cfg, s, now=2000)
    assert not check_session(cfg, s, now=1000 + 31 * 86400)
    assert not check_session(cfg, s.replace(s[-1], "0" if s[-1] != "0" else "1"), now=2000)
    assert not check_session(AuthConfig(pin="9999"), s, now=2000)   # PIN change invalidates sessions


def test_writes_mode_keeps_reads_and_kiosk_open():
    c = client(AuthConfig(tokens=(TOKEN,)))
    assert c.get("/api/state").status_code == 200
    assert c.get("/kiosk").status_code == 200
    r = c.post("/api/brew")
    assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Bearer")
    assert c.post("/api/brew", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.post("/api/brew", headers={"Authorization": f"Bearer {TOKEN}"}).json() == {"brewed": True}


def test_all_mode_protects_reads_but_not_healthz():
    c = client(AuthConfig(tokens=(TOKEN,), mode="all"))
    assert c.get("/api/state").status_code == 401
    assert c.get("/healthz").status_code == 200
    assert c.get("/api/state", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200


def test_pin_login_cookie_and_csrf():
    c = client(AuthConfig(pin="4821"))
    assert "PIN" in c.get("/login").text
    bad = c.post("/login", data={"pin": "0000"}, follow_redirects=False)
    assert bad.status_code == 401
    ok = c.post("/login", data={"pin": "4821", "next": "//evil.example"}, follow_redirects=False)
    assert ok.status_code == 303 and ok.headers["location"] == "/"          # no open redirect
    assert "HttpOnly" in ok.headers["set-cookie"] and "SameSite=Strict" in ok.headers["set-cookie"]
    assert c.post("/api/brew", headers={"Origin": "http://hub.local"}).status_code == 200
    assert c.post("/api/brew").status_code == 200                           # same-origin fetch w/o Origin
    assert c.post("/api/brew", headers={"Origin": "http://evil.example"}).status_code == 403
    c.get("/logout", follow_redirects=False)
    c.cookies.clear()
    assert c.post("/api/brew").status_code == 401


def test_json_login_and_html_redirect_in_all_mode():
    c = client(AuthConfig(pin="4821", mode="all"))
    r = c.get("/kiosk", headers={"Accept": "text/html"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login?next=/kiosk")
    assert c.post("/login", json={"pin": "4821"}).json() == {"ok": True}
    assert c.get("/kiosk").status_code == 200


def test_lockout_after_failures():
    now = [1000.0]
    c = client(AuthConfig(pin="4821", max_failures=3, lockout_s=60), clock=lambda: now[0])
    for _ in range(3):
        assert c.post("/login", json={"pin": "1111"}).status_code == 401
    assert c.post("/login", json={"pin": "4821"}).status_code == 429        # locked even with the right PIN
    now[0] += 61
    assert c.post("/login", json={"pin": "4821"}).status_code == 200


def test_query_token_only_when_enabled():
    assert client(AuthConfig(tokens=(TOKEN,), mode="all")).get(f"/kiosk?token={TOKEN}").status_code == 401
    c = client(AuthConfig(tokens=(TOKEN,), mode="all", allow_query_token=True))
    assert c.get(f"/kiosk?token={TOKEN}").status_code == 200
    assert c.post(f"/api/brew?token={TOKEN}").status_code == 401            # never for writes


def test_trusted_network_bypass():
    app = plain_app()
    app.add_middleware(LanAuthMiddleware, config=AuthConfig(tokens=(TOKEN,), trusted_networks=("10.0.0.0/8",)))

    async def go(ip):
        t = httpx.ASGITransport(app=app, client=(ip, 5000))
        async with httpx.AsyncClient(transport=t, base_url="http://hub") as c:
            return (await c.post("/api/brew")).status_code

    assert asyncio.run(go("10.1.2.3")) == 200
    assert asyncio.run(go("192.168.1.9")) == 401


def test_install_on_real_hub_app(tmp_path: Path):
    hub = Hub(SimulatedMachine("expert"), Store(tmp_path / "d.db"), demo=True)
    app = create_app(hub, start_loop=False)
    assert install(app, AuthConfig()).enabled is False                       # no-op without credentials
    install(app, AuthConfig(tokens=(TOKEN,)))
    asyncio.run(hub.poll_once())
    with TestClient(app) as c:
        assert c.get("/api/state").status_code == 200
        assert c.post("/api/brew", json={"recipe": "espresso"}).status_code == 401
        r = c.post("/api/brew", json={"recipe": "espresso"}, headers={"Authorization": f"Bearer {TOKEN}"})
        assert r.status_code == 200 and r.json()["simulated"] is True


def test_proxy_forwards_and_strips_token():
    hub = FakeHub()
    app = create_proxy("http://upstream", AuthConfig(tokens=(TOKEN,)), transport=hub.transport)
    with TestClient(app) as c:
        assert c.get("/api/state").json()["connected"] is True
        assert c.post("/api/brew", json={"recipe": "espresso"}).status_code == 401
        r = c.post("/api/brew", json={"recipe": "espresso"}, headers={"Authorization": f"Bearer {TOKEN}"})
        assert r.status_code == 200
    brew_req = [r for r in hub.requests if r.url.path == "/api/brew"][0]
    assert "authorization" not in brew_req.headers
