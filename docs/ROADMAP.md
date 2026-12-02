# Roadmap: future improvements

_Researched December 2026. Prototypes for the top ideas are in [`extensions/`](../extensions/)._

## Summary

The hub already reads and controls the Expert/Prodigio and Vertuo Next well, logs history the
machine itself does not keep, and runs a live kiosk. The biggest gaps are not in the protocol:

1. **Security.** The dashboard has no authentication, so anyone on the Wi-Fi can start a brew.
   A PIN/token layer is cheap and comes first.
2. **Reach.** Alerts only show on the screen. Push notifications and a Home Assistant/MQTT
   bridge make the hub useful when nobody is looking at the kiosk.
3. **Reliability.** Community projects have, in 2026, learned a lot about why BLE links to these
   machines fail (range, stale bonds, backoff). Folding that into `ble.py` is high value, low risk.
4. **Protocol coverage.** The community has decoded more since this project started (Vertuo Next
   advertisements carry status, VMini firmware/shadow, Barista recipe/language, Wi-Fi provisioning),
   and a typed library (`nespresso-ble`) now covers Barista and Vertuo Up/Mini.

Six prototypes are on this branch, all as separate processes that use only the hub's public
HTTP/SSE API: **notifier, MQTT bridge (Home Assistant discovery), Prometheus metrics + Grafana,
LAN auth (middleware + proxy), capsule inventory + caffeine/cost, scheduled brew with interlocks.**
Each runs against the demo hub, ships a compose sidecar, and has offline tests (53 new tests).

Legend for findings: **[D]** documented with a source · **[C]** community-reported (issue
threads, READMEs; may be wrong or firmware-specific) · **[I]** our own idea, not verified.

## Prioritized ideas

Effort: S ≤ 1 day, M ≤ 1 week, L > 1 week. Risk = chance it breaks something or does not work.

| # | Idea | User value | Effort | Risk | Dependencies | Status |
|---|---|---|---|---|---|---|
| 1 | LAN auth: PIN for phones, tokens for scripts | Stops anyone on the Wi-Fi from brewing or changing settings | S | Low | none (hook: 1 line) | **prototype** (`extensions/lan_auth`) |
| 2 | Push notifications with quiet hours + de-dup | Know about tank/descale/container/error/brew-done away from the kiosk | S | Low | ntfy/Telegram/Pushover/Apprise account | **prototype** (`extensions/notifier`) |
| 3 | MQTT bridge with Home Assistant discovery | Machine appears in HA with zero YAML; automations, voice, HomeKit/Matter via HA | M | Low | MQTT broker | **prototype** (`extensions/mqtt_bridge`) |
| 4 | BLE reliability: failure backoff, RSSI hint, onboarding delays, connection release | Fewer "disconnected" screens; does not lock the official app out | S–M | Medium (core BLE code) | none | idea (core change spec below) |
| 5 | Backup of `keys.json` + `usage.db` | Losing the key can burn a pairing slot; history is irreplaceable | S | Low | none | idea |
| 6 | Capsule inventory, reorder date, caffeine + cost | "3 capsules left, reorder by Friday"; daily caffeine estimate | M | Low | none | **prototype** (`extensions/inventory`) |
| 7 | Prometheus `/metrics` + Grafana dashboard | Long-term graphs, alerting via Alertmanager | S | Low | Prometheus/Grafana | **prototype** (`extensions/metrics`) |
| 8 | Scheduled brew with arm-before-use + interlocks | Coffee ready when you walk in | M | **High** (hot liquid, no cup sensor) | model with remote brew | **prototype** (`extensions/scheduler`) |
| 9 | Advertisement-based live status (Vertuo Next) | ~1 s updates without holding a connection | M | Medium | none | idea |
| 10 | ESPHome Bluetooth proxy as the radio | Hub (Pi) can sit anywhere; ESP32 next to the machine | M–L | Medium | ESP32, `bleak-esphome` | idea |
| 11 | Kiosk presence wake (PIR/HA occupancy) | Screen off when nobody is there; less burn-in and power | S–M | Low | PIR sensor or HA | idea |
| 12 | Vertuo Up/Mini + Barista support via `nespresso-ble` | Two more machine families beyond "detected only" | M | Medium | `nespresso-ble` (2026) | idea |
| 13 | `/api/events?since=` + command audit log | Sidecars never miss events; know who brewed | S | Low | core hook | idea |
| 14 | Error detail decoding (`3A23`) + `watch` capture tool | Real error text instead of "error present" | M–L | Low | captures from owners | idea (research) |
| 15 | HTTPS (Caddy / Tailscale Serve) | PIN not sniffable; phone access from outside | S | Low | domain or tailnet | idea |
| 16 | Habit insights + morning-routine prediction | "You usually have a 2nd cup at 10:40" on the kiosk | M | Low | usage history | idea |
| 17 | Smart-plug energy monitoring | kWh and cost per cup, standby draw | M | Low | Shelly/Tasmota plug | idea |
| 18 | Kiosk touch interactions | Tap to brew/stop on the Pi touchscreen (with arm) | M | Medium | UI redesign branch | idea |
| 19 | Multi-machine | Office / two machines in one hub | L | Medium | data model change | idea |
| 20 | E-ink display variant | Silent, always-on, no burn-in | L | Low | Waveshare panel | idea |
| 21 | Cloud features (remote descale start, firmware info) | Parity with the official app | L | High (undocumented cloud API) | Nespresso account | idea (not recommended yet) |

### Now / Next / Later

- **Now** (small, high value, prototypes exist): 1 LAN auth, 2 notifier, 5 backups, 4 BLE reliability,
  13 events endpoint (makes 2/3/6 robust). Land the two one-line hooks (auth, metrics).
- **Next**: 3 MQTT/HA bridge, 6 inventory, 7 metrics, 9 advertisement status, 11 presence wake,
  15 HTTPS, 12 Vertuo Up/Mini + Barista read support.
- **Later**: 8 scheduled brew (only after 1 and an explicit UI for arming), 10 ESPHome proxy,
  14 error decoding, 16 habits, 17 energy, 18 touch, 19 multi-machine, 20 e-ink, 21 cloud.

## Top ideas in detail

### 1. LAN auth (prototype: `extensions/lan_auth`)

**What:** `writes` mode (default) requires a credential for every non-GET `/api/*` request, so
the kiosk and the read-only dashboard keep working without login while brew/stop/settings need
a PIN (phones: enter once at `/login`, 30-day signed cookie) or `Authorization: Bearer <token>`
(sidecars, Home Assistant). `all` mode protects reads too. Lockout after 5 failures per IP,
CSRF Origin check for cookie writes, constant-time compares.

**Fit:** pure ASGI middleware, so `StreamingResponse` SSE in `server.py` is not buffered.
Exact core hook, in `nespresso_hub/server.py` `create_app()`, just before `return app`:

```python
    from extensions.lan_auth import install; install(app)   # no-op unless NESPRESSO_HUB_PIN/_TOKEN set
```

Until then, `python -m extensions.lan_auth` runs it as a reverse proxy in front of an unmodified
hub (set `HOST=127.0.0.1` on the hub). Also wanted in core later: `NESPRESSO_HUB_PIN` /
`NESPRESSO_HUB_TOKEN` in `docker-compose.yml` and `.env.example`, and a PIN prompt in
`dashboard/index.html` when an action returns 401 (UI branch).

**Acceptance:** with a PIN set, `POST /api/brew` without credentials → 401; after `/login` → 200;
cross-origin cookie POST → 403; `/kiosk`, `/api/state`, `/api/stream` stay open in `writes` mode;
no PIN/token configured → behaviour identical to today. (All covered by `tests/extensions/test_lan_auth.py`,
including `install()` on the real `create_app`.)

### 2. Notifications (prototype: `extensions/notifier`)

**What:** SSE listener → `Tracker` (edge detection) → `Policy` (event filter, 30-min cooldown,
re-arm on clear, quiet hours with a morning digest, critical bypass) → backends (ntfy, Telegram,
Pushover, generic webhook, Apprise for email and 100+ services). "Hub lost the machine" only
fires after a grace period because BLE drops are routine.

**Fit:** uses `GET /api/stream` (`state` events). No core change. Later, the same `Policy` could
run inside the hub and be configured from the settings tab (`POST /api/hub` already stores
key/values in `store.kv`).

**Acceptance:** demo hub tank-empty → exactly one notification until it is refilled; brew → one
"Coffee is ready"; quiet hours hold non-critical alerts and send one digest after; a failing
backend does not block others. Verified live against the demo hub (`brew_done` printed within
a second of the brew ending); tests mock every service.

### 3. MQTT bridge + Home Assistant discovery (prototype: `extensions/mqtt_bridge`)

**What:** one retained device-discovery message (HA 2024.11+ device-based discovery **[D]**; a
per-entity mode for older HA/openHAB), a retained JSON state topic, LWT availability, a second
availability topic for "hub has the machine", re-announce on `homeassistant/status = online`.
Brew/stop buttons are opt-in (`--brew-buttons`), only for models that brew, and re-checked
(ready, no alerts) before every press.

**Fit:** public API only. Unlocks HA automations, the HA HomeKit Bridge and Matter bridges
(HA exposes MQTT entities onward) **[I]**, voice via HA Assist, Node-RED via MQTT.
Alternative considered: a native HA custom integration talking to the hub's REST/SSE. More work,
and two community HA integrations already talk BLE directly (renaudallard, bulldog5046); MQTT
keeps the Pi as the single BLE owner, which matters because the machine accepts only one BLE
connection at a time **[C]**.

**Acceptance:** with a broker, HA shows a "Nespresso" device with state/cups/problem sensors;
values update within a second of a change; pressing "Brew espresso" with the tank empty is
refused with a reason on `…/last_command`. Verified live with the `amqtt` broker + demo hub
(discovery with 19 components, state updates, a refused press while the demo tank was empty,
then a successful press that raised cups today from 3 to 4).

### 4. BLE reliability (core change, spec only)

Findings from renaudallard/homeassistant_nespresso_smart issues #5 and #19 (2026) **[C]**:
- Writes with response time out at about −90 dBm while short reads still work, showing up as
  `UNLIKELY_ERROR (14)` (BlueZ) or 133 (ESPHome) on the TX-level write; moving the radio to about
  −71 dBm fixed onboarding on the first try.
- The official Android app waits 1.6 s after connecting to a bonded device and 3 s before onboarding.
- After four consecutive failures, back off to one attempt about every ten minutes.
- ESP-IDF error 97 = stale bond the machine no longer accepts; the proxy erases it and the next
  connection pairs again. Do not factory-reset the machine for this.
- A persistent connection did not help; poll-and-release is recommended.

**Changes** (in `nespresso_hub/ble.py` `NespressoBLE.connect()`/onboarding and `server.py` `Hub.run()`):
1. In `Hub.run()`: count consecutive `poll_once()` failures; after 4, sleep 600 s (reset on success).
   Today it retries every ≤ 15 s forever.
2. In `friendly_error()`: when the error is GATT 14/133 and the last RSSI from `scan()` is below
   −85 dBm, say "signal too weak (RSSI x dBm): move the Pi or use an ESPHome proxy within 1–3 m".
3. In onboarding: `await asyncio.sleep(1.6)` after connect, 3 s before writing `3A61`/`3A41`.
4. Release the connection between polls (configurable) so the official app can still connect.

**Acceptance:** with the machine out of range, log lines drop from 4/min to 1/10 min after the
4th failure; a −90 dBm onboarding failure produces the range hint; existing tests unchanged.

### 5. Backups of `keys.json` and `usage.db` (idea)

**What:** daily `sqlite3` online backup (`Connection.backup`, safe while the hub writes) of
`usage.db` and a copy of `keys.json` into `data/backups/` with 14-day rotation, plus an optional
`restic`/`rclone` target. Optional encryption of the key copy (`age`).
**Why:** a lost key means re-pairing, which uses one of a limited number of slots (bulldog5046
reports "around 25", recoverable only with JTAG **[C]**; renaudallard says each machine stores one
CMID and accepts a new one only while it holds none **[C]**; the two reports disagree, so treat
keys as precious either way).
**Fit:** a sidecar script with read access to `./data` (not an HTTP client), or a `/api/backup`
endpoint in core. **Acceptance:** restore of a backup into a fresh container keeps history and
reconnects without re-pairing.

### 6. Capsule inventory + caffeine + cost (prototype: `extensions/inventory`)

**What:** per-capsule-type stock (`add house 50 --price 0.62 --caffeine 65`), recipe→capsule map,
each logged brew consumes one capsule (hot water none), low-stock alert with "reorder by" date
from the recent consumption rate and a delivery lead time, caffeine per day with a daily limit
alert (400 mg, the FDA figure for healthy adults **[D]**), cost per day/month.
Caffeine defaults are estimates: Nespresso publishes ranges, e.g. Original espresso 50–130 mg and
lungo 70–110 mg; Vertuo espresso 60–150 mg, Gran Lungo 120–200 mg **[D, via Nespresso FAQ as
reported by search results; the FAQ host was unreachable from the research sandbox]**.
**Fit:** listens to SSE `usage` events and their `recent` list; own SQLite file. Gap: `recent`
holds 12 events, so long outages lose brews; fixed by idea 13. Later: show stock/caffeine on the
kiosk (UI branch) and sync with the machine's own stock counter on the Expert (`3A12` bits 16–26).
**Acceptance:** verified live: 3 capsules, low-at 2 → after a lungo, one low-stock alert with a
reorder date; hot water consumes nothing; caffeine alert once when the limit is crossed.

### 7. Prometheus metrics + Grafana (prototype: `extensions/metrics`)

**What:** text-format exporter (no client library), Grafana dashboard JSON. Sidecar mode follows
SSE; in-process mode is a router. Exact core hook in `create_app()` before `return app`:

```python
    from extensions.metrics.router import metrics_router; app.include_router(metrics_router(hub))
```

**Acceptance:** `curl /metrics` shows `nespresso_up 1`, the current state, alert flags and counters;
verified live: state flipped to `brewing` and back, `nespresso_cups_logged_total` incremented.

### 8. Scheduled brew (prototype: `extensions/scheduler`)

**What:** `HH:MM[@days]=recipe[:temp]` entries. **Safety caveat: a remote brew pours whether
or not a cup is under the spout, and the machine reports neither cup nor fresh capsule.** So a run
only fires if someone armed it within 14 h (place cup + capsule, then arm via CLI or `POST /arm`),
one arm per brew, and only when connected, `ready`, alert-free, slider closed (Expert), on a model
that accepts remote brew. Remote brew is rejected by Vertuo Pop and Creatista (they acknowledge
and stay idle) **[C]**; Expert/Prodigio/Vertuo Next accept it; on Expert-style firmware the
machine may need the lever cycled between remote brews (bulldog5046) **[C]**. There is no
documented BLE pre-heat; a brew is the only remote action that heats.
**Acceptance:** verified live: unarmed run → skipped with reason, armed run → brewed and arm
consumed, next run → skipped; busy machine → retried within the window.

### 9. Advertisement-based status (idea)

"On the Vertuo Next family the advertisement itself carries the machine status bytes", giving
~1 s updates without a connection **[C, renaudallard README]**. **Fit:** a passive
`BleakScanner` callback in `ble.py` that decodes the manufacturer data with `decode_vertuo_status`
and calls `Hub.on_status`; polling then only reads counters. Needs a real capture to pin the byte
offset. **Acceptance:** state changes on the kiosk within 2 s with no active connection.

### 10. ESPHome Bluetooth proxy (idea)

An ESP32 running ESPHome `bluetooth_proxy` with `active: true` can carry GATT connections
**[D, esphome.io]**; `bleak-esphome` lets a stand-alone Python app (not only HA) use it as a bleak
backend **[D, project README]**. Pairing through a proxy works but needs ESPHome ≥ 2023.6, and
the 2026 community config used ESP-IDF 5.5.4 and 2 connection slots **[C]**. **Fit:** an
`NESPRESSO_ESPHOME=host:port:key` option that registers the remote scanner before `scan()`/
`connect()` in `ble.py`. **Acceptance:** demo of the Pi in another room controlling the machine.

### 11. Kiosk presence wake (idea)

A PIR sensor on a Pi GPIO (or an HA occupancy entity over MQTT) toggles the display with
`wlr-randr --output HDMI-A-1 --off/--on` (Wayland, Pi OS Bookworm) or `vcgencmd display_power`
(legacy) **[I]**. No camera. Fits `deploy/pi/setup.sh` as an optional systemd unit; also wake on
SSE `brew_started`. **Acceptance:** screen off after 5 min without motion, on within 1 s of motion.

### 12. Vertuo Up/Mini and Barista via `nespresso-ble` (idea)

`nespresso-ble` 0.1.6 (July 2026, by an HA core contributor) is an async, typed client covering
the Barista, Vertuo Next and Vertuo Mini (VMini) families, with polling and push streams **[D, PyPI]**.
renaudallard's integration additionally exposes VMini firmware-update status/progress, a
"check firmware update" action and the device shadow JSON, and Barista recipe select, display
language and recipe-slot count **[C]**. VMini goes to standby after ~20 min idle and stops
advertising; firmware 4.5.3 only notifies a few states **[C]**. **Fit:** a `machine` adapter in
`ble.py` that delegates VMini/Barista to `nespresso-ble` while keeping the existing interface
(`connect/snapshot/on_status`). **Acceptance:** a Vertuo Up shows state and water hardness on the kiosk.

### 13. `/api/events?since=` and command audit (core hook, idea)

`GET /api/events?since=<ts>&kinds=brew,descale` → `store.events(since, kinds)`; makes the
inventory and any future sidecar loss-free across restarts. In the brew/stop/settings handlers,
`hub.store.add("command", detail=f"{action} from {request.client.host}")` gives an audit trail
(and a "who brewed" line on the kiosk). Both are a few lines in `server.py`.

## Research notes by area

### Protocol coverage (what is still open)
- **Error detail `3A23`**: still undocumented here; renaudallard shows a numeric "error code" on
  Vertuo Next and text on Vertuo Up, plus an "error log code" sensor on Vertuo Next **[C]**. The
  piitaya cloud integration exposes "error code" and "error origin" from the cloud **[C]**. Plan:
  add a `watch` mode to `python -m nespresso_hub.ble` (hold the connection, log every notify/read
  change, like `nespresso.watch`) and collect captures while forcing errors (open lid mid-brew).
- **Auto power-off**: renaudallard removed the entity; the first two bytes of `3A44` were once
  read as a delay in minutes, meaning unknown **[C]**. Matches our "always `FF FF`". Keep read-only.
- **Vertuo Up/Mini**: own GATT, firmware/shadow, see idea 12.
- **Barista**: recipe select + language + slots, see idea 12.
- **Wi-Fi config**: provisioning exists (scan networks, join with a two-letter market code,
  passphrase sent in clear, DHCP only, outcome states like `wrong_password`, `no_internet`) **[C]**;
  "WiFi current settings characteristic has no handler in the decompiled SDK" **[C]**. Recommendation:
  do not implement provisioning in the hub (see Security).
- **Pop/Creatista brew limits**: acknowledge the write and stay idle **[C]**, consistent with our docs.
- **Maintenance commands**: descaling, rinsing and emptying are sent via Nespresso's cloud, not BLE;
  milk-system cleaning sends nothing (instruction screens) **[C, renaudallard #8]**.
- **Firmware differences**: Expert detected via platform code as Vertuo Next failed onboarding
  only because of range; Expert "descaling needed" may read set right after reset (bit 5); capsule
  counter reads 65535 when stock tracking is off **[C, #19]**.

### Smart home
HA via MQTT discovery (prototype). Direct-BLE HA integrations exist (renaudallard 2026, active;
bulldog5046, older), so the hub's added value is the history, kiosk and being the single BLE owner.
HomeKit via HA's HomeKit Bridge and Matter via HA bridges are reachable once entities exist in HA
**[I]**. Node-RED: MQTT or the notifier's webhook backend. A cloud-only HA integration
(piitaya/ha-nespresso-cloud) is read-only and covers Vertuo models without BLE **[C]**.

### Notifications
ntfy publishes via HTTP POST with `Title`/`Priority`/`Tags` headers and bearer tokens for
protected topics **[D]**; Telegram `sendMessage`, Pushover messages API, Apprise for email and
others. Quiet hours and de-dup are in the prototype's `Policy`.

### Usage intelligence
Inventory/caffeine/cost (prototype). Morning-routine prediction: `store.usage()` already computes
`avg_first_cup_hour` and a weekday×hour heatmap; a per-weekday median first-cup time would drive
a "pre-arm reminder" notification at night and a "your usual" card **[I]**.

### Observability & ops
Prometheus (prototype), backups (idea 5), BLE backoff (idea 4), auth (prototype), HTTPS via Caddy
with an internal CA or Tailscale Serve **[I]**, multi-machine (L: `Hub` is single-machine; would
need a machine id on events and per-machine SSE).

### Kiosk / hardware
Presence wake (idea 11); touchscreen tap-to-brew only with arm-before-use (UI branch); smart plug:
Shelly Gen2 plugs expose local power readings, so a sidecar can attribute energy to brews **[I]**;
e-ink: render a simplified `/kiosk` server-side to PNG every minute **[I]**; voice via HA Assist
on the MQTT entities **[I]**.

### Security
- **CVE-2018-20960**: Nespresso Prodigio lacks Bluetooth connection security; NVD CVSS 3.0 8.1;
  no vendor fix listed **[D]**. Pen Test Partners (Ken Munro, April 2018) showed control of a
  Prodigio over BLE without any pairing step **[D, via CVE records; original page unreachable from
  the sandbox]**. Fortinet's Axelle Apvrille used the Prodigio for BLE hacking talks (BSides
  Munich 2020, Insomni'hack 2023): enumeration, authorization, recovering the brew command from
  the app or a capture **[D]**.
- **Pairing-slot exhaustion** (~25, JTAG to clear) **[C]**: an attacker in range, or a buggy client
  that re-pairs on every connect, can brick pairing. Hub: never auto-generate a new key if
  `keys.json` exists but fails; back it up (idea 5); log every onboarding attempt.
- **Clear-text Wi-Fi provisioning** **[C]**: the Wi-Fi passphrase crosses BLE unencrypted. Hub:
  do not implement; if ever added, admin-only, behind auth, with a warning to provision at 1 m.
- **The hub itself**: no auth today (fixed by prototype 1); do not log keys or the `pairingKey`
  seed (current code does not); keep `keys.json` 0600 (already); add a per-client brew rate limit
  and the audit trail (idea 13); HTTPS for anything beyond the LAN.

## Sources

Protocol and community projects
- renaudallard/homeassistant_nespresso_smart (README; issues #1, #3, #5, #8, #19, #21): https://github.com/renaudallard/homeassistant_nespresso_smart
- Issue #5 (proxy pairing, error 97, backoff): https://github.com/renaudallard/homeassistant_nespresso_smart/issues/5
- Issue #8 (maintenance commands are cloud-only): https://github.com/renaudallard/homeassistant_nespresso_smart/issues/8
- Issue #19 (Expert onboarding, RSSI, app delays): https://github.com/renaudallard/homeassistant_nespresso_smart/issues/19
- bulldog5046/ha_nespresso_integration: https://github.com/bulldog5046/ha_nespresso_integration
- nespresso-ble on PyPI (0.1.6, July 2026): https://pypi.org/project/nespresso-ble/ · repo https://github.com/joostlek/nespresso-ble
- piitaya/ha-nespresso-cloud: https://github.com/piitaya/ha-nespresso-cloud
- HA community thread (single BLE connection, tikismoke history): https://community.home-assistant.io/t/nespresso-integration/127407
- farminf gist (Expert frames): https://gist.github.com/farminf/94f681eaca2760212f457ac59da99f23

Smart home, notifications, observability
- Home Assistant 2024.11 release (MQTT device-based discovery): https://home-assistant.io/blog/2024/11/06/release-202411/
- HA MQTT button: https://www.home-assistant.io/integrations/button.mqtt/ · MQTT discovery: https://home-assistant.io/docs/mqtt/discovery/
- ESPHome Bluetooth proxy: https://esphome.io/components/bluetooth_proxy/
- bleak-esphome: https://github.com/Bluetooth-Devices/bleak-esphome
- ntfy publishing: https://docs.ntfy.sh/publish · ntfy access tokens (NixOS wiki): https://wiki.nixos.org/wiki/Ntfy

Caffeine
- Nespresso FAQ, caffeine per capsule (US): https://www.contact.nespresso.com/faq/us/en/detail/111 · (CA): https://www.contact.nespresso.com/faq/ca/en/detail/5239
- US FDA, "Spilling the Beans: How Much Caffeine is Too Much?": https://www.fda.gov/consumers/consumer-updates/spilling-beans-how-much-caffeine-too-much

Security
- CVE-2018-20960: https://www.tenable.com/cve/CVE-2018-20960 · https://app.opencve.io/cve/CVE-2018-20960
- Pen Test Partners, Hacking the Nespresso Prodigio and Jura E8: https://www.pentestpartners.com/security-blog/hacking-the-nespresso-prodigio-and-jura-e8-coffee-machines
- Fortinet, BSides Munich 2020 slides: https://filestore.fortinet.com/fortiguard/research/nespresso-bsidesmunich.pdf · event page https://fortiguard.com/events/3595/bsides-munich-2020-hacking-your-smart-coffee-machine
- Fortinet, Insomni'hack 2023 slides: https://filestore.fortinet.com/fortiguard/research/nesjump.pdf

Not reachable from the research sandbox (cited via search-result summaries only): pentestpartners.com,
filestore.fortinet.com, contact.nespresso.com, home-assistant.io, docs.ntfy.sh, bleak-esphome docs.
Details attributed to them should be re-checked against the pages.
