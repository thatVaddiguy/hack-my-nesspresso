# Extensions

Optional add-ons for Nespresso Hub, prototyped from [docs/ROADMAP.md](../docs/ROADMAP.md).
Each one is a separate process that talks to a running hub over its **public** API
(`/api/state`, `/api/usage`, `/api/stream`, `/api/brew`, `/api/stop`), so none of them
needs a change in `nespresso_hub/`. Two of them also ship an in-process variant
that needs a one-line hook in `create_app` (described in the roadmap).

| Add-on | Run | What it does |
|---|---|---|
| [notifier](notifier/) | `python -m extensions.notifier` | Alerts (tank empty, descale, container full, error, brew done, hub lost the machine) to ntfy, Telegram, Pushover, Apprise, webhooks; quiet hours + de-duplication |
| [mqtt_bridge](mqtt_bridge/) | `python -m extensions.mqtt_bridge` | MQTT with Home Assistant discovery: sensors, problem binary sensors, opt-in brew/stop buttons |
| [metrics](metrics/) | `python -m extensions.metrics` | Prometheus `/metrics` exporter + Grafana dashboard; or `metrics_router(hub)` in-process |
| [lan_auth](lan_auth/) | `python -m extensions.lan_auth` | PIN/token auth: drop-in ASGI middleware, or a reverse proxy in front of an unmodified hub |
| [inventory](inventory/) | `python -m extensions.inventory` | Capsule stock, low-stock + reorder date, caffeine and cost per day/month |
| [scheduler](scheduler/) | `python -m extensions.scheduler` | Scheduled brew that only fires when armed (cup placed) and the machine is ready and alert-free |

Shared code: [`common/`](common/) has `HubClient` (REST + reconnecting SSE with backoff)
and `Tracker` (turns successive state payloads into edge events like `tank_empty` or `brew_done`).

## Install

```bash
pip install -r requirements-extensions.txt
python -m nespresso_hub.server --demo --port 8077 &      # or your real hub
python -m extensions.notifier --hub http://localhost:8077 --dry-run
```

Every add-on reads `NESPRESSO_HUB_URL` and, if the hub is protected by `lan_auth`,
`NESPRESSO_HUB_TOKEN` (sent as `Authorization: Bearer`).

## Docker (sidecars)

```bash
docker compose -f docker-compose.yml -f extensions/docker-compose.extensions.yml up -d --build notifier metrics
```

[`docker-compose.extensions.yml`](docker-compose.extensions.yml) defines one service per add-on,
all built from [`extensions/Dockerfile`](Dockerfile), all on host networking next to the hub.
Put secrets (ntfy topic, Telegram token, MQTT password, PIN) in `.env`, never in a tracked file.

## Tests

`python -m pytest -q tests/extensions`: offline; the hub is faked with `httpx.MockTransport`,
MQTT with an in-memory client, and notification services with captured requests.
