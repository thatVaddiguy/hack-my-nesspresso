"""MQTT bridge with Home Assistant discovery.

    python -m extensions.mqtt_bridge --hub http://localhost:8077 --mqtt-host localhost
    python -m extensions.mqtt_bridge --brew-buttons      # also expose brew/stop buttons (cup under the spout!)

Env: NESPRESSO_HUB_URL MQTT_HOST MQTT_PORT MQTT_USERNAME MQTT_PASSWORD MQTT_TLS=1
     MQTT_NODE_ID MQTT_DISCOVERY_PREFIX MQTT_DISCOVERY_STYLE=device|entity MQTT_BREW_BUTTONS=1
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os

from ..common.hubclient import HubClient
from .bridge import Bridge, PahoMqtt


def _bool(v: str | None) -> bool:
    return (v or "").strip().lower() in ("1", "true", "yes", "on")


def parse_args(argv=None):
    env = os.environ.get
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hub", default=env("NESPRESSO_HUB_URL", "http://localhost:8077"))
    ap.add_argument("--hub-public-url", default=env("NESPRESSO_HUB_PUBLIC_URL"),
                    help="URL shown as 'Visit device' in Home Assistant")
    ap.add_argument("--mqtt-host", default=env("MQTT_HOST", "localhost"))
    ap.add_argument("--mqtt-port", type=int, default=int(env("MQTT_PORT", "1883")))
    ap.add_argument("--mqtt-username", default=env("MQTT_USERNAME"))
    ap.add_argument("--mqtt-tls", action="store_true", default=_bool(env("MQTT_TLS")))
    ap.add_argument("--node-id", default=env("MQTT_NODE_ID", "kitchen"))
    ap.add_argument("--discovery-prefix", default=env("MQTT_DISCOVERY_PREFIX", "homeassistant"))
    ap.add_argument("--discovery-style", choices=("device", "entity"), default=env("MQTT_DISCOVERY_STYLE", "device"),
                    help="device = one message (HA 2024.11+); entity = classic per-entity topics")
    ap.add_argument("--brew-buttons", action="store_true", default=_bool(env("MQTT_BREW_BUTTONS")))
    return ap.parse_args(argv)


async def amain(a) -> None:
    loop = asyncio.get_running_loop()
    inbox: asyncio.Queue = asyncio.Queue()
    ref: list = [None]
    mqtt = PahoMqtt(a.mqtt_host, a.mqtt_port, ref, inbox, loop, a.mqtt_username,
                    os.environ.get("MQTT_PASSWORD"), a.mqtt_tls)
    hub = HubClient(a.hub)
    bridge = Bridge(mqtt, hub, a.node_id, prefix=a.discovery_prefix, style=a.discovery_style,
                    brew_buttons=a.brew_buttons, hub_url=a.hub_public_url or a.hub)
    ref[0] = bridge
    mqtt.start(bridge.t["availability"])
    try:
        await bridge.run(inbox)
    finally:
        mqtt.stop(bridge.t["availability"])
        await hub.aclose()


def main(argv=None) -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        asyncio.run(amain(parse_args(argv)))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
