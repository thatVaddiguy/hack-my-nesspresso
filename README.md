# hack-my-nespresso ☕

A live dashboard for your Nespresso machine. Run it on a Raspberry Pi next to the machine, plug in
a monitor, and keep a coffee dashboard on screen all the time.

- **Live**: the machine pushes status changes over Bluetooth; the hub streams them to every open
  screen instantly (Server-Sent Events). Start a brew and every screen shows "Brewing" within a second.
- **`/kiosk`**: full-screen wall display: clock, machine state, cups today, 21-day chart, weekday×hour
  heatmap, recipe mix, recent activity, descaling progress. Fits 1080p, 720p, the 7" Pi screen and
  portrait monitors; dims at night and shifts by a couple of pixels so an always-on screen doesn't burn in.
- **`/`**: full dashboard with two tabs:
  - **Usage**: KPIs, charts, maintenance, machine info.
  - **Controls & settings**: remote brew, custom recipe, water hardness, capsule counter, hub settings,
    "Improve your Nespresso" tips.

What the machine exposes, and what you can change, per model: **[docs/PROTOCOL.md](docs/PROTOCOL.md)**.

> Nespresso machines with Wi-Fi only talk to Nespresso's cloud; there is no known local Wi-Fi API.
> All local data and control is over **Bluetooth LE**, so the Pi needs to be within ~5–10 m of the machine.

## Look

The dashboard stars a little coffee-machine character living in a pastel garden (a dusky "night garden"
in dark mode). It reacts to the live machine state: it breathes and blinks when ready, shivers while
heating, sticks its tongue out in concentration while pouring into a filling cup, pants when the water
tank is empty, puffs its cheeks when the capsule container is full, scratches itself when it needs
descaling, sleeps in a nightcap in power-save, slumps when offline and goes dizzy on an error. A new cup
gets a hop and a burst of bean confetti. Tap it for a reaction. The state is always written out in text too.

![The character in every mood](docs/screenshots/moods.png)

| Main page (`/`) | Phone |
|---|---|
| ![Main page, light](docs/screenshots/home-light.png) | ![Phone, water tank empty](docs/screenshots/phone-light-thirsty.png) |
| ![Main page, dark, Vertuo body brewing](docs/screenshots/home-dark-vertuo-brewing.png) | ![Phone, dark, asleep](docs/screenshots/phone-dark-asleep.png) |

Wall display (`/kiosk`), 1920×1080, 1280×720, the 7" 800×480 screen and portrait:

![Kiosk 1080p](docs/screenshots/kiosk-1920x1080.png)
![Kiosk 720p, error mood](docs/screenshots/kiosk-1280x720-error.png)
![Kiosk 800x480, brewing](docs/screenshots/kiosk-800x480-brewing.png)
<img src="docs/screenshots/kiosk-portrait-vertuo.png" alt="Kiosk portrait, Vertuo body" width="360">

**Preview any mood** without changing real data: add `?mock=` to either page, with `ready`, `heating`,
`brewing`, `tank_empty`, `full`, `descale`, `asleep`, `offline`, `error`, `busy` or `celebrate`
(e.g. `/kiosk?mock=brewing`). `?body=vertuo` or `?body=original` previews the other body shape, and
`?theme=light|dark` forces a theme. Animations pause while the tab is hidden and turn off under the
system "reduce motion" setting.

## Raspberry Pi: one command

Raspberry Pi OS Bookworm **with desktop**, Pi 3/4/5 (any monitor, or the official touchscreen):

```bash
git clone https://github.com/thatVaddiguy/hack-my-nesspresso.git ~/hack-my-nesspresso
cd ~/hack-my-nesspresso
./deploy/pi/setup.sh --demo      # try it with a simulated machine first
./deploy/pi/setup.sh             # then switch to your real machine
sudo reboot                      # boots straight into the full-screen kiosk
```

The script:
1. installs Docker and turns on Bluetooth;
2. starts the hub container (restarts automatically, survives reboots);
3. installs a Chromium kiosk that opens `/kiosk` at login and relaunches if it ever closes;
4. turns off screen blanking and sets the Pi to boot straight into the desktop.

Headless Pi / Pi OS Lite: `./deploy/pi/setup.sh --no-kiosk`, then open `http://<pi-ip>:8077/kiosk` on any screen.

## Docker anywhere

```bash
cp .env.example .env             # set TZ; NESPRESSO_DEMO=1 to try without a machine
docker compose up -d --build
# http://<host>:8077/        dashboard
# http://<host>:8077/kiosk   wall display
```

The container talks to the host's Bluetooth stack (BlueZ) over D-Bus (`/run/dbus` is mounted). The host only needs
`bluetooth` running. The machine is found automatically (`NESPRESSO_ADDRESS=auto`). Data lives in `./data`:

| File | Why it matters |
|---|---|
| `data/usage.db` | your brew history (the machine itself keeps none) |
| `data/keys.json` | the pairing key. **Keep it**: machines only have ~25 pairing slots |

Useful commands:
```bash
docker compose logs -f
docker compose exec nespresso-hub python -m nespresso_hub.ble scan      # list machines in range
docker compose exec nespresso-hub python -m nespresso_hub.ble dump      # read everything it exposes
docker compose exec nespresso-hub python -m nespresso_hub.wifi_scan     # find Wi-Fi models on the LAN
```

Prebuilt images for amd64/arm64/armv7 are published by CI to `ghcr.io/thatvaddiguy/hack-my-nesspresso`
from the default branch; set `NESPRESSO_IMAGE` in `.env` to pull instead of building on the Pi.

## Without Docker

```bash
pip install -r requirements.txt
python -m nespresso_hub.server --demo                         # simulated machine
python -m nespresso_hub.server --host 0.0.0.0                 # real machine, auto-discovered
python -m nespresso_hub.server --address AA:BB:CC:DD:EE:FF --model expert
```

| Setting | CLI | Env |
|---|---|---|
| Demo mode | `--demo` | `NESPRESSO_DEMO=1` |
| Machine | `--address auto\|AA:BB:…` | `NESPRESSO_ADDRESS` |
| Model override | `--model expert\|prodigio\|next\|pop\|popplus\|lattissima\|creatista\|up\|barista` | `NESPRESSO_MODEL` |
| Share the app's pairing slot | `--seed <32-hex pairingKey>` | `NESPRESSO_SEED` |
| Data folder | `--data` | `NESPRESSO_DATA` |
| Listen | `--host` / `--port` | `HOST` / `PORT` |

## Layout

| Path | What |
|---|---|
| `nespresso_hub/protocol.py` | UUIDs, model detection, status/info decoders, command encoders (pure, tested) |
| `nespresso_hub/ble.py` | Bluetooth scan/auto-discovery, auth, read-all, settings writes, brew (`bleak`) |
| `nespresso_hub/wifi_scan.py` | LAN discovery: mDNS, SSDP, ping/ARP sweep, port + HTTP fingerprint |
| `nespresso_hub/store.py` | SQLite event log → usage statistics |
| `nespresso_hub/simulator.py` | Fake machine with live activity for demo mode |
| `nespresso_hub/server.py` | FastAPI hub: BLE notify + poll loop, SSE stream, REST API, recommendations |
| `dashboard/index.html` | Dashboard + kiosk (one file, no external dependencies, light/dark) |
| `Dockerfile`, `docker-compose.yml` | Multi-arch container, Bluetooth via host D-Bus |
| `deploy/pi/setup.sh` | Raspberry Pi installer: Docker, Bluetooth, hub, Chromium kiosk |
| `.github/workflows/docker.yml` | Tests + multi-arch image build/publish |

## API

`GET /api/stream` (SSE: `state`, `usage` events) · `GET /api/state` · `GET /api/usage?days=30` · `GET /api/discover` · `GET /healthz` ·
`POST /api/brew {recipe, temperature}` · `POST /api/brew/custom {coffee_ml, water_ml}` · `POST /api/stop` ·
`POST /api/settings/water_hardness {level}` · `POST /api/settings/capsule_counter {count}` ·
`POST /api/hub {poll_seconds, capsule_price, descale_every_cups}` · `POST /api/maintenance/descale`
