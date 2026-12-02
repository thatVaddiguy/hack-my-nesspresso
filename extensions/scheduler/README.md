# scheduler

Brew at a set time, safely. **A remote brew pours hot liquid whether or not a cup is under the
spout**, and the machine cannot report a cup or a fresh capsule. So:

1. **Arm before use.** A schedule only fires if someone armed it within `--arm-ttl` hours
   (default 14). Place a cup and a capsule in the evening, then arm:
   `python -m extensions.scheduler arm`, or `POST /arm` on `--http-port` (phone shortcut,
   Home Assistant `rest_command`, an NFC tag). One arm = one brew.
2. **Interlocks** at fire time: hub reachable, machine connected, model accepts remote brew
   (Expert, Prodigio, Vertuo Next; not Vertuo Pop / Creatista / Lattissima / Up / Barista),
   recipe supported, state `ready`, no alerts (tank, container, descale, error), Expert
   slider closed. Busy states (heating, brewing, reconnecting) are retried until the window
   (3 min) closes; then the run is reported as skipped.
3. **Every outcome is reported** (brewed / skipped with reasons) through the notifier backends.

```bash
python -m extensions.scheduler run --hub http://localhost:8077 \
    --at "07:05@weekdays=espresso" --at "09:30@weekends=lungo:high" --notify ntfy --http-port 8099
python -m extensions.scheduler arm | disarm | status
python -m extensions.scheduler run ... --dry-run       # all checks, never sends the brew
```

Entry format: `HH:MM[@days]=recipe[:low|medium|high]`; days: `daily`, `weekdays`, `weekends`,
`mon-fri`, `sat,sun`, `fri-mon`. `--no-arm-required` exists for setups with a real cup sensor
and refuses to start without an explicit extra flag.

There is no documented pre-heat command over BLE. A brew is the only remote action that heats
the machine; hot water (`=hot_water`) can serve as a warm-up rinse, cup required just the same.

Set `SCHEDULER_TOKEN` to require `Authorization: Bearer` on `/arm` and `/disarm`.
Compose: the `scheduler` service in [`../docker-compose.extensions.yml`](../docker-compose.extensions.yml).
