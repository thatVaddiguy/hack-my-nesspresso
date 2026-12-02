# hack-my-nespresso ☕

Find Nespresso machines on your network or over Bluetooth, read everything they expose,
change what can be changed, and see it all in a two-tab dashboard:

- **Usage**: cups per day, weekday×hour heatmap, recipe mix, streak, est. monthly spend,
  machine capsule counter, descaling progress, machine info (serial, firmware, MAC).
- **Controls & settings**: live alerts, remote brew (recipe + temperature), custom recipe
  sliders, water-hardness slider, capsule counter, hub settings, and "Improve your Nespresso"
  tips generated from your machine state and usage.

Full protocol findings (what's readable, what's writable, per model): **[docs/PROTOCOL.md](docs/PROTOCOL.md)**.

> **Key finding:** Nespresso machines with Wi-Fi only talk to Nespresso's cloud; there is no
> known local Wi-Fi API. All local data and control is over **Bluetooth LE**, so run the hub
> on a laptop or Raspberry Pi near the machine.

## Quick start

```bash
pip install -r requirements.txt

# 1. Try the dashboard with a simulated machine
python -m nespresso_hub.server --demo           # → http://127.0.0.1:8077

# 2. Find your machine
python -m nespresso_hub.ble scan                # Bluetooth (this is the one that matters)
python -m nespresso_hub.wifi_scan               # Wi-Fi/LAN: mDNS, SSDP, ping sweep, port probe

# 3. Dump everything it exposes (authenticates once, key saved in ~/.nespresso_hub/keys.json)
python -m nespresso_hub.ble dump AA:BB:CC:DD:EE:FF

# 4. Run the hub against the real machine
python -m nespresso_hub.server --address AA:BB:CC:DD:EE:FF --model expert
#   --model: expert | prodigio | next | pop | popplus | lattissima | creatista | up | barista
#   --host 0.0.0.0 to open the dashboard from your phone on the same Wi-Fi
```

⚠ Machines have a limited number of pairing slots (~25). The hub generates one key and reuses
it. Don't delete `~/.nespresso_hub/keys.json`. To reuse the official app's slot instead, pass
your account `pairingKey` with `--seed` (see docs).

## Layout

| Path | What |
|---|---|
| `nespresso_hub/protocol.py` | UUIDs, model detection, status/info decoders, command encoders (pure, tested) |
| `nespresso_hub/ble.py` | Bluetooth scan, auth, read-all, write settings, brew (`bleak`) |
| `nespresso_hub/wifi_scan.py` | LAN discovery: mDNS, SSDP, ping/ARP sweep, port + HTTP fingerprint |
| `nespresso_hub/store.py` | SQLite event log → usage statistics |
| `nespresso_hub/simulator.py` | Fake machine + seeded history for demo mode |
| `nespresso_hub/server.py` | FastAPI hub: poll loop, REST API, recommendations, serves dashboard |
| `dashboard/index.html` | Two-tab dashboard (no external dependencies, light/dark, mobile) |
| `tests/` | `pytest`: decoders checked against published worked examples, API flow |

## API

`GET /api/state` · `GET /api/usage?days=30` · `GET /api/discover` ·
`POST /api/brew {recipe, temperature}` · `POST /api/brew/custom {coffee_ml, water_ml}` · `POST /api/stop` ·
`POST /api/settings/water_hardness {level}` · `POST /api/settings/capsule_counter {count}` ·
`POST /api/hub {poll_seconds, capsule_price, descale_every_cups}` · `POST /api/maintenance/descale`
