# mqtt_bridge

Publishes the hub's state to MQTT and announces it to Home Assistant with MQTT discovery,
so the machine shows up as a device with no YAML. Works with any broker (Mosquitto add-on, etc.).

```bash
pip install paho-mqtt
python -m extensions.mqtt_bridge --hub http://localhost:8077 --mqtt-host 192.168.1.10 \
    --mqtt-username ha --node-id kitchen          # MQTT_PASSWORD from the environment
python -m extensions.mqtt_bridge ... --brew-buttons   # also brew/stop buttons
```

**Entities** (device "Nespresso"): machine state, cups today, cups last 7 days, capsule counter,
cups since descale, alerts text, firmware; binary sensors (device class `problem`) for water tank
empty, descaling needed, capsule container full, machine error; `running` for brewing;
`connectivity` for the hub's Bluetooth link.

**Brew buttons** are off by default: a remote brew pours whether or not a cup is there. With
`--brew-buttons` the bridge adds one button per recipe the model supports (none on Vertuo Pop /
Creatista / Lattissima / Up / Barista, which ignore remote brew) plus "Stop brewing". The bridge
re-checks before every press: model can brew, recipe exists, state is `ready`, no active alerts.
The result of each press is published on `nespresso_hub/<node>/last_command`.

| Topic | Retained | Content |
|---|---|---|
| `homeassistant/device/<node>/config` | yes | device discovery (`--discovery-style entity` for per-entity topics on HA < 2024.11) |
| `nespresso_hub/<node>/state` | yes | JSON: state, flags, counters, cups |
| `nespresso_hub/<node>/availability` | yes | bridge `online` / `offline` (MQTT last will) |
| `nespresso_hub/<node>/machine_availability` | yes | hub has the machine over BLE |
| `nespresso_hub/<node>/cmd/brew` ← `espresso` | no | brew (if enabled) |
| `nespresso_hub/<node>/cmd/stop` | no | stop |

Discovery is re-sent when Home Assistant publishes `online` on `homeassistant/status`.
To remove the device, publish an empty retained message to the discovery topic.

Verified against a local broker (`amqtt`) and the demo hub; tests use an in-memory client.
Compose: the `mqtt-bridge` service in [`../docker-compose.extensions.yml`](../docker-compose.extensions.yml).
