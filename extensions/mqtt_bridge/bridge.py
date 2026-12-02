"""Hub SSE  <->  MQTT, with Home Assistant discovery.

The MQTT client is abstracted (`publish`, `subscribe`) so the logic is tested
with a fake; `PahoMqtt` is the real implementation (paho-mqtt 2.x).
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Protocol

from ..common.hubclient import HubClient
from . import discovery as D

log = logging.getLogger("extensions.mqtt_bridge")


class MqttLike(Protocol):
    def publish(self, topic: str, payload: str, retain: bool = False) -> None: ...
    def subscribe(self, topic: str) -> None: ...


class Bridge:
    def __init__(self, mqtt: MqttLike, hub: HubClient, node_id: str = "kitchen", base: str | None = None,
                 prefix: str = "homeassistant", style: str = "device", brew_buttons: bool = False,
                 hub_url: str | None = None):
        self.mqtt, self.hub = mqtt, hub
        self.node_id = D.slug(node_id)
        self.base = base or f"nespresso_hub/{self.node_id}"
        self.prefix, self.style, self.brew_buttons, self.hub_url = prefix, style, brew_buttons, hub_url
        self.t = D.topics(self.base)
        self.state: dict = {}
        self.usage: dict | None = None
        self._disc_sig: str | None = None

    # ----------------------------------------------------------- outbound
    def subscriptions(self) -> list[str]:
        return [f"{self.t['command']}/#", f"{self.prefix}/status"]

    def on_connected(self) -> None:
        self.mqtt.publish(self.t["availability"], "online", retain=True)
        for s in self.subscriptions():
            self.mqtt.subscribe(s)
        self._disc_sig = None
        if self.state:
            self.publish_all()

    def publish_discovery(self, force: bool = False) -> None:
        caps = ((self.state.get("machine") or {}).get("capabilities")) or {}
        sig = json.dumps([caps, (self.state.get("machine") or {}).get("model")], sort_keys=True)
        if not force and sig == self._disc_sig:
            return
        for topic, payload in D.build_discovery(self.node_id, self.base, self.state, self.prefix, self.style,
                                                self.brew_buttons, self.hub_url).items():
            self.mqtt.publish(topic, json.dumps(payload), retain=True)
        self._disc_sig = sig

    def publish_state(self) -> None:
        self.mqtt.publish(self.t["machine_availability"],
                          "online" if self.state.get("connected") else "offline", retain=True)
        self.mqtt.publish(self.t["state"], json.dumps(D.flatten_state(self.state, self.usage), default=str),
                          retain=True)

    def publish_all(self) -> None:
        self.publish_discovery()
        self.publish_state()

    async def on_event(self, kind: str, data: dict) -> None:
        if kind == "state":
            self.state = data
            self.publish_all()
        elif kind == "usage":
            self.usage = data
            if self.state:
                self.publish_state()

    # ------------------------------------------------------------ inbound
    async def on_message(self, topic: str, payload: str) -> None:
        if topic == f"{self.prefix}/status":
            if payload.strip() == "online":   # Home Assistant restarted: re-announce
                self.publish_discovery(force=True)
                self.publish_state()
            return
        if not topic.startswith(self.t["command"] + "/"):
            return
        cmd = topic[len(self.t["command"]) + 1:]
        result: dict
        try:
            if cmd == "brew":
                result = await self._brew(payload.strip().lower())
            elif cmd == "stop":
                result = {"ok": True, **await self.hub.stop()}
            else:
                result = {"ok": False, "error": f"unknown command {cmd!r}"}
        except Exception as e:
            result = {"ok": False, "error": str(e)}
        log.info("command %s %s -> %s", cmd, payload, result)
        self.mqtt.publish(f"{self.base}/last_command", json.dumps({"cmd": cmd, "arg": payload, **result}))

    async def _brew(self, recipe: str) -> dict:
        if not self.brew_buttons:
            return {"ok": False, "error": "brew commands are disabled (start with --brew-buttons)"}
        m = self.state.get("machine") or {}
        caps = m.get("capabilities") or {}
        st = m.get("status") or {}
        if not caps.get("brew_over_ble"):
            return {"ok": False, "error": "this model does not accept remote brew"}
        if recipe not in (caps.get("recipes") or ()):
            return {"ok": False, "error": f"unknown recipe {recipe!r}"}
        if st.get("state") != "ready" or st.get("alerts"):
            return {"ok": False, "error": f"machine not ready ({st.get('state')}; {st.get('alerts') or 'no alerts'})"}
        return {"ok": True, **await self.hub.brew(recipe)}

    # -------------------------------------------------------------- main
    async def run(self, inbox: asyncio.Queue, max_reconnects: int | None = None) -> None:
        async def consume():
            while True:
                topic, payload = await inbox.get()
                await self.on_message(topic, payload)

        c = asyncio.create_task(consume())
        try:
            async for kind, data in self.hub.stream(max_reconnects=max_reconnects):
                await self.on_event(kind, data)
        finally:
            c.cancel()


class PahoMqtt:
    """paho-mqtt 2.x wrapper: LWT on the availability topic, callbacks marshalled onto asyncio."""

    def __init__(self, host: str, port: int, bridge_ref: list, inbox: asyncio.Queue,
                 loop: asyncio.AbstractEventLoop, username: str | None = None, password: str | None = None,
                 tls: bool = False, client_id: str = "nespresso-hub-bridge"):
        import paho.mqtt.client as mqtt

        self._bridge_ref, self._inbox, self._loop = bridge_ref, inbox, loop
        self.c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
        if username:
            self.c.username_pw_set(username, password)
        if tls:
            self.c.tls_set()
        self.host, self.port = host, port
        self.c.on_connect = self._on_connect
        self.c.on_message = self._on_message
        self.c.reconnect_delay_set(1, 60)

    def start(self, availability_topic: str) -> None:
        self.c.will_set(availability_topic, "offline", retain=True)
        self.c.connect_async(self.host, self.port, keepalive=30)
        self.c.loop_start()

    def stop(self, availability_topic: str) -> None:
        self.c.publish(availability_topic, "offline", retain=True).wait_for_publish(2)
        self.c.loop_stop()
        self.c.disconnect()

    def publish(self, topic: str, payload: str, retain: bool = False) -> None:
        self.c.publish(topic, payload, qos=1, retain=retain)

    def subscribe(self, topic: str) -> None:
        self.c.subscribe(topic, qos=1)

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code.is_failure:
            log.warning("MQTT connect failed: %s", reason_code)
            return
        log.info("MQTT connected to %s:%s", self.host, self.port)
        self._loop.call_soon_threadsafe(self._bridge_ref[0].on_connected)

    def _on_message(self, client, userdata, msg):
        self._loop.call_soon_threadsafe(self._inbox.put_nowait,
                                        (msg.topic, msg.payload.decode("utf-8", "replace")))
