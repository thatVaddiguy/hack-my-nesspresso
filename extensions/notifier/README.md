# notifier

Listens to the hub's SSE stream and pushes alerts to your phone.

```bash
python -m extensions.notifier --hub http://localhost:8077 --dry-run          # print only
NTFY_TOPIC=<long-random-topic> python -m extensions.notifier --backend ntfy --quiet-hours 22:00-07:00
TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=... python -m extensions.notifier --backend telegram --backend ntfy
```

| Event | Default | Severity |
|---|---|---|
| `tank_empty`, `descale_needed`, `container_full`, `cleaning_needed` | on | warning (cleaning: info) |
| `machine_error` | on | critical (ignores quiet hours) |
| `brew_done` | on | info |
| `hub_disconnected` | on, only after `--disconnect-grace` (180 s) | warning |
| `brew_started`, `stock_low` | off (add with `--events`) | info |

- **De-duplication:** the same alert is not re-sent within `--cooldown` (30 min); when an
  alert clears (tank refilled) it re-arms, so the next occurrence is sent right away.
- **Quiet hours:** `--quiet-hours 22:00-07:00`; `--quiet-mode defer` (default) sends one
  digest when quiet hours end, `drop` discards. Critical events always go through.
- **Backends:** `console`, `ntfy` (self-hosted or ntfy.sh; `NTFY_TOKEN` for protected topics),
  `telegram`, `pushover`, `webhook` (`NOTIFY_WEBHOOK_URL`: Home Assistant webhook trigger, Node-RED, n8n),
  `apprise` (`pip install apprise`; `APPRISE_URLS="mailtos://... discord://..."`, also covers email).
  A failing backend is logged and does not block the others.

All settings have env equivalents (`NOTIFY_BACKENDS`, `NOTIFY_EVENTS`, `NOTIFY_QUIET_HOURS`,
`NOTIFY_COOLDOWN_S`, `NOTIFY_DISCONNECT_GRACE_S`). A public ntfy.sh topic is readable by anyone
who guesses its name: use a long random topic, or a token on a self-hosted server.

Compose: the `notifier` service in [`../docker-compose.extensions.yml`](../docker-compose.extensions.yml).
