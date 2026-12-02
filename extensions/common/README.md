# common

- `HubClient(base_url, token)`: `get_state()`, `get_usage()`, `brew()`, `stop()`, and
  `stream()`, a reconnecting SSE reader (1 s → 60 s jittered backoff, reset on data).
  Reads `NESPRESSO_HUB_URL` / `NESPRESSO_HUB_TOKEN` when no arguments are given.
- `Tracker.update(state)`: compares successive `/api/state` payloads and returns `HubEvent`s:
  `brew_started`, `brew_done` (with duration), `tank_empty`, `descale_needed`, `container_full`,
  `cleaning_needed`, `machine_error`, `stock_low`, their `*_cleared` counterparts,
  `hub_disconnected` / `hub_connected`. Alerts already active on the first payload are reported.
- `brew_events_from_usage(usage, after_ts)`: new brew rows from a `usage` payload.
