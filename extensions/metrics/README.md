# metrics

Prometheus metrics for the hub, two ways:

1. **Sidecar exporter** (no core change): follows `/api/stream`, serves `/metrics`.
   ```bash
   python -m extensions.metrics --hub http://localhost:8077 --port 9877
   curl localhost:9877/metrics
   ```
2. **In-process router** (one-line hook in `nespresso_hub/server.py` `create_app`, before `return app`):
   ```python
   from extensions.metrics.router import metrics_router; app.include_router(metrics_router(hub))
   ```
   Then scrape `http://<pi>:8077/metrics`. Tested against the real `create_app` with the simulator.

| Metric | Type | Notes |
|---|---|---|
| `nespresso_up` | gauge | hub has a BLE link to the machine |
| `nespresso_machine_info{model,firmware,address,demo}` | gauge | always 1 |
| `nespresso_machine_state{state}` | gauge | 1 for the current state |
| `nespresso_brewing` | gauge | |
| `nespresso_alert{alert}` | gauge | water_tank_empty, descaling_needed, capsule_container_full, cleaning_needed, error_present, capsule_stock_low |
| `nespresso_capsule_counter`, `nespresso_water_hardness` | gauge | from the machine |
| `nespresso_cups_logged_total` | counter | all brews the hub has logged; use `increase()` |
| `nespresso_cups_today`, `nespresso_cups_last_7_days`, `nespresso_cups_since_descale`, `nespresso_streak_days` | gauge | |
| `nespresso_last_brew_timestamp_seconds`, `nespresso_last_descale_timestamp_seconds`, `nespresso_state_updated_timestamp_seconds` | gauge | |
| `nespresso_recipe_cups_window{recipe,window_days}`, `nespresso_tank_empty_events_window` | gauge | over the usage window (30 days) |

Prometheus scrape config:
```yaml
scrape_configs:
  - job_name: nespresso
    scrape_interval: 30s
    static_configs: [{ targets: ["raspberrypi.local:9877"] }]
```

Grafana: import [`grafana-dashboard.json`](grafana-dashboard.json) (link status, state, cups today,
cups since descale, time since last brew, cups per hour, recipe mix, alert timeline).

`nespresso_machine_state` only exports the current state, so after a change the old series goes
stale (Prometheus drops it after ~5 min). Use `nespresso_machine_state == 1` in queries.
Compose: the `metrics` service in [`../docker-compose.extensions.yml`](../docker-compose.extensions.yml).
