# inventory

Capsule stock, low-stock alerts with a reorder date, and caffeine + cost per day and month.
Keeps its own SQLite file (`~/.nespresso_hub/inventory.db`), never writes to `usage.db`.

```bash
python -m extensions.inventory add house 50 --price 0.62 --caffeine 65 --low-at 10
python -m extensions.inventory add decaf 20 --price 0.70 --caffeine 3
python -m extensions.inventory map lungo decaf        # which capsule a recipe uses (default: "house")
python -m extensions.inventory follow --hub http://localhost:8077 --notify ntfy --caffeine-limit 400
python -m extensions.inventory status                 # JSON report
```

How it works: every `usage` event from `/api/stream` carries the hub's recent log; each new
`brew` row consumes one capsule of the mapped type (hot water consumes none). Replays are
ignored (keyed by timestamp). On first start it only records the newest brew as a baseline, so
past history is not charged to today's stock.

- **Low stock:** one alert per capsule type when the count reaches `--low-at`, with days left
  and a reorder-by date (`--lead-days` delivery time, default 3). Re-arms after a restock.
- **Caffeine:** one alert per day at `--caffeine-limit` mg (default 400 mg, the figure the
  US FDA cites for healthy adults). Defaults are **estimates** (espresso/ristretto 60 mg,
  lungo/americano 90 mg); Nespresso publishes ranges only, so set `--caffeine` per capsule.
- **Cost:** capsule price × cups, today and this calendar month.

Known gap: the `recent` list holds the last 12 events, so if the follower is down during
more than ~12 events those brews are not charged. An `/api/events?since=` endpoint in core
(roadmap) would close it.

Compose: the `inventory` service in [`../docker-compose.extensions.yml`](../docker-compose.extensions.yml).
