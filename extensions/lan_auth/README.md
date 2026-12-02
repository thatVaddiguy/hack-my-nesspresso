# lan_auth

The hub has no authentication: anyone on the Wi-Fi can `POST /api/brew`. This adds a PIN for
phones and bearer tokens for scripts/sidecars.

**Option A, drop-in middleware** (one line in `nespresso_hub/server.py` `create_app`, before `return app`):
```python
from extensions.lan_auth import install; install(app)   # no-op unless NESPRESSO_HUB_PIN / _TOKEN is set
```

**Option B, reverse proxy** (no core change): bind the hub to loopback and put the proxy on the LAN.
```bash
HOST=127.0.0.1 python -m nespresso_hub.server ...
NESPRESSO_HUB_PIN=4821 NESPRESSO_HUB_TOKEN="$(openssl rand -hex 24)" \
    python -m extensions.lan_auth --hub http://127.0.0.1:8077 --port 8078
```
Responses are streamed, so the live SSE feed works through the proxy. The proxy strips
`Authorization` before forwarding.

| Setting (env) | Default | Meaning |
|---|---|---|
| `NESPRESSO_HUB_PIN` | none | 4–12 digits; log in once at `/login`, cookie lasts 30 days |
| `NESPRESSO_HUB_TOKEN` / `NESPRESSO_HUB_TOKENS` | none | one or more bearer tokens (space separated) |
| `NESPRESSO_HUB_AUTH_MODE` | `writes` | `writes`: only non-GET `/api/*` need auth, so `/kiosk` and the dashboard stay readable; `all`: everything except `/healthz`, `/login` |
| `NESPRESSO_HUB_TRUSTED_NETWORKS` | none | CIDRs exempt from auth, e.g. `127.0.0.1/32` |
| `NESPRESSO_HUB_QUERY_TOKEN` | off | allow `?token=` on GET (kiosk URL in `all` mode) |
| `NESPRESSO_HUB_SECRET` | derived from PIN+tokens | cookie signing key; changing the PIN logs everyone out |

Protections: constant-time comparisons, HMAC-signed `HttpOnly; SameSite=Strict` session cookie,
Origin check on cookie-authenticated writes (CSRF), 5 failed attempts per IP → 5-minute lockout,
no open redirects from `/login?next=`. It is LAN-grade: over plain HTTP a PIN can be sniffed on
the same Wi-Fi. For anything beyond the LAN use HTTPS (Caddy/Tailscale, see the roadmap).

The current dashboard does not know about `/login`; in `writes` mode a phone gets a 401 on brew
until it has visited `/login` once. A login prompt in the UI is listed in the roadmap.

Compose: the `auth-proxy` service in [`../docker-compose.extensions.yml`](../docker-compose.extensions.yml).
