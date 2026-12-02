"""Bluetooth LE discovery and control of Nespresso machines (uses `bleak`).

    python -m nespresso_hub.ble scan              # list nearby machines
    python -m nespresso_hub.ble dump <address>    # connect, authenticate, read everything

The auth key is stored in ~/.nespresso_hub/keys.json per machine address and
reused: machines have a limited number of pairing slots (~25 reported), so
never generate a new key per connection.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from . import protocol as P

log = logging.getLogger(__name__)
KEY_FILE = Path(os.environ.get("NESPRESSO_HUB_HOME", Path.home() / ".nespresso_hub")) / "keys.json"


def friendly_error(e: Exception) -> str:
    """Turn low-level Bluetooth failures into something a person can act on."""
    msg = str(e) or type(e).__name__
    low = msg.lower()
    if isinstance(e, FileNotFoundError) or "system_bus_socket" in low or "dbus" in low and "connect" in low:
        return ("Bluetooth unavailable: can't reach BlueZ over D-Bus. On the host run "
                "`sudo systemctl enable --now bluetooth`; in Docker mount /run/dbus (see docker-compose.yml).")
    if "no bluetooth adapters" in low or "org.bluez.error.notready" in low or "not powered" in low:
        return "No working Bluetooth adapter. Check `bluetoothctl show` and `rfkill unblock bluetooth` on the host."
    if "no nespresso machine found" in low:
        return msg
    if "not found" in low and "device" in low:
        return "Machine not in range or asleep. Open/close the capsule lever to wake it."
    if "notpermitted" in low or "insufficient auth" in low or "0x02" in low:
        return "Machine refused the pairing key. It may be paired to too many devices. See docs/PROTOCOL.md §3."
    return msg


@dataclass
class Found:
    address: str
    name: str | None
    rssi: int | None
    model_key: str
    model: str


async def scan(timeout: float = 8.0) -> list[Found]:
    from bleak import BleakScanner

    seen = await BleakScanner.discover(timeout=timeout, return_adv=True)
    out = []
    for dev, adv in seen.values():
        key = P.identify(adv.local_name or dev.name, adv.service_uuids)
        if key:
            out.append(Found(dev.address, adv.local_name or dev.name, adv.rssi, key, P.MODELS[key].name))
    return sorted(out, key=lambda f: -(f.rssi or -999))


def _load_keys() -> dict[str, str]:
    try:
        return json.loads(KEY_FILE.read_text())
    except (OSError, ValueError):
        return {}


def _save_key(address: str, key: bytes) -> None:
    keys = _load_keys()
    keys[address.upper()] = key.hex()
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    KEY_FILE.write_text(json.dumps(keys, indent=2))
    KEY_FILE.chmod(0o600)


class NespressoBLE:
    """Connects to one Vertuo-Next-family or Original-line (Expert/Prodigio) machine.

    Barista and Vertuo Up/Mini use different GATT layouts and are detected but
    only offer read-only basics here.
    """

    def __init__(self, address: str = "auto", model_key: str | None = None, seed: str | None = None):
        """address="auto" scans and picks the strongest Nespresso in range.
        model_key=None takes the model from the advertisement (falls back to "next")."""
        self.address = address
        self._forced_model = model_key
        self.model_key = model_key or "next"
        self.model = P.MODELS[self.model_key]
        self.seed = seed
        self._client = None
        self._resp: asyncio.Queue[bytes] = asyncio.Queue()
        self.on_status: Callable[[P.Status], None] | None = None
        self.on_disconnect: Callable[[], None] | None = None
        self._params = b""

    # ------------------------------------------------------------ connection
    async def connect(self) -> None:
        from bleak import BleakClient

        if self.address.lower() == "auto" or self._forced_model is None:
            found = await scan(8)
            match = [f for f in found if self.address.lower() == "auto" or f.address.upper() == self.address.upper()]
            if not match:
                raise RuntimeError("No Nespresso machine found over Bluetooth (is it awake and in range?)")
            if self.address.lower() == "auto":
                self.address = match[0].address
                log.info("Auto-selected %s (%s)", match[0].name, match[0].address)
            if self._forced_model is None:
                self.model_key = match[0].model_key
                self.model = P.MODELS[self.model_key]
                self._forced_model = self.model_key

        self._client = BleakClient(self.address, timeout=20,
                                   disconnected_callback=lambda _: self.on_disconnect and self.on_disconnect())
        await self._client.connect()
        if self.model.family in (P.Family.VERTUO, P.Family.ORIGINAL):
            await self._authenticate()
            await self._client.start_notify(P.UUID.COMMAND_RESPONSE, lambda _, d: self._resp.put_nowait(bytes(d)))
            await self._client.start_notify(P.UUID.MACHINE_STATUS, self._status_cb)

    async def disconnect(self) -> None:
        if self._client:
            await self._client.disconnect()

    async def _authenticate(self) -> None:
        c = self._client
        keys = _load_keys()
        key_hex = keys.get(self.address.upper())
        raw_state = (await c.read_gatt_char(P.UUID.PAIRING_STATE))[0]
        state = P.PairingState(raw_state) if raw_state in P.PairingState._value2member_map_ \
            else P.PairingState.UNKNOWN
        if key_hex is None or state in (P.PairingState.NONE, P.PairingState.UNDEFINED):
            key = P.generate_auth_key(self.seed)
            log.info("Onboarding with new key (pairing state %s)", state.name)
            await c.write_gatt_char(P.UUID.TX_LEVEL, P.TX_LEVEL_LOW, response=True)
            await c.write_gatt_char(P.UUID.AUTH_KEY, key, response=True)
            for _ in range(10):
                await asyncio.sleep(1)
                s = (await c.read_gatt_char(P.UUID.PAIRING_STATE))[0]
                if s not in (P.PairingState.NONE, P.PairingState.UNDEFINED):
                    break
            else:
                raise RuntimeError("Machine did not accept the key (stuck in NONE/UNDEFINED). "
                                   "Try factory-reset pairing or pass your account pairingKey as seed.")
            _save_key(self.address, key)
        else:
            key = bytes.fromhex(key_hex)
            await c.write_gatt_char(P.UUID.AUTH_KEY, key, response=True)
        await c.read_gatt_char(P.UUID.MACHINE_STATUS)  # raises if auth failed

    def _decode_status(self, raw: bytes) -> P.Status:
        if self.model.family == P.Family.ORIGINAL:
            return P.decode_original_status(raw, self._params)
        return P.decode_vertuo_status(raw)

    def _status_cb(self, _h, data: bytearray) -> None:
        if self.on_status:
            self.on_status(self._decode_status(bytes(data)))

    async def _read(self, uuid: str) -> bytes | None:
        try:
            return bytes(await self._client.read_gatt_char(uuid))
        except Exception as e:  # characteristic absent on this model
            log.debug("read %s failed: %s", uuid, e)
            return None

    async def _command(self, frame: bytes, timeout: float = 5.0) -> dict:
        while not self._resp.empty():
            self._resp.get_nowait()
        await self._client.write_gatt_char(P.UUID.COMMAND_REQUEST, frame, response=True)
        try:
            r = P.decode_command_response(await asyncio.wait_for(self._resp.get(), timeout))
            return {"sent": frame.hex(), "cmd": r.cmd, "sub": r.sub, "payload": r.payload.hex()}
        except asyncio.TimeoutError:
            return {"sent": frame.hex(), "response": None}

    # --------------------------------------------------------------- reads
    async def snapshot(self) -> dict:
        r = self._read
        self._params = await r(P.UUID.MACHINE_PARAMS) or b""
        status_raw = await r(P.UUID.MACHINE_STATUS) or b""
        info_raw = await r(P.UUID.MACHINE_INFO)
        hard_raw = await r(P.UUID.USER_SETTINGS)
        caps_raw = await r(P.UUID.CAPSULE_COUNTER)
        serial_raw = await r(P.UUID.SERIAL)
        wifi_raw = await r(P.UUID.WIFI_CURRENT)
        err_raw = await r(P.UUID.ERROR_INFO)
        status = self._decode_status(status_raw)
        caps = P.decode_capsule_counter(caps_raw) if caps_raw else None
        return {
            "address": self.address,
            "model_key": self.model_key,
            "model": self.model.name,
            "capabilities": asdict(self.model),
            "status": {**asdict(status), "alerts": status.alerts},
            "info": asdict(P.decode_machine_info(info_raw)) if info_raw else None,
            "serial": P.decode_serial(serial_raw) if serial_raw else None,
            "capsule_counter": caps,
            "capsule_stock": status.capsule_stock,
            "water_hardness": P.decode_water_hardness(hard_raw) if hard_raw else None,
            "raw": {"user_settings": hard_raw.hex() if hard_raw else None,
                    "wifi_current": wifi_raw.hex() if wifi_raw else None,
                    "error_info": err_raw.hex() if err_raw else None},
        }

    # --------------------------------------------------------------- writes
    async def set_water_hardness(self, level: int) -> None:
        await self._client.write_gatt_char(P.UUID.USER_SETTINGS, P.water_hardness_command(level), response=False)

    async def set_capsule_counter(self, count: int) -> None:
        await self._client.write_gatt_char(P.UUID.CAPSULE_COUNTER, P.capsule_counter_command(count), response=False)

    async def brew(self, recipe: P.Recipe, temperature: P.Temperature = P.Temperature.MEDIUM) -> dict:
        if not self.model.brew_over_ble:
            raise RuntimeError(f"{self.model.name} does not accept brew commands over BLE")
        if not self.model.temperature:
            temperature = P.Temperature.MEDIUM
        return await self._command(P.brew_command(recipe, temperature))

    async def brew_custom(self, coffee_ml: int, water_ml: int, temperature=P.Temperature.MEDIUM) -> dict:
        if not self.model.custom_recipe:
            raise RuntimeError(f"{self.model.name} has no custom recipe over BLE")
        await self._command(P.custom_recipe_command(coffee_ml, water_ml))
        return await self._command(P.brew_command(P.Recipe.CUSTOM, temperature))

    async def stop(self) -> dict:
        return await self._command(P.STOP_BREW)


# ------------------------------------------------------------------ CLI
def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan")
    s.add_argument("--timeout", type=float, default=8)
    d = sub.add_parser("dump")
    d.add_argument("address", nargs="?", default="auto", help="BLE address, or 'auto' (default)")
    d.add_argument("--model", default=None, help=f"one of {list(P.MODELS)}")
    d.add_argument("--seed", help="32-hex pairingKey from your Nespresso account (optional)")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO)

    try:
        _run_cli(a)
    except KeyboardInterrupt:
        pass
    except Exception as e:
        raise SystemExit(f"✗ {friendly_error(e)}")


def _run_cli(a) -> None:
    if a.cmd == "scan":
        found = asyncio.run(scan(a.timeout))
        print(f"{len(found)} Nespresso machine(s) over Bluetooth:")
        for f in found:
            print(f"  ☕ {f.address}  {f.name!s:28} {f.model:24} RSSI {f.rssi}")
        if not found:
            print("  none - is Bluetooth on, and is the machine awake (open/close the head)?")
    else:
        async def run():
            m = NespressoBLE(a.address, a.model, a.seed)
            await m.connect()
            try:
                print(json.dumps(await m.snapshot(), indent=2))
            finally:
                await m.disconnect()
        asyncio.run(run())


if __name__ == "__main__":
    main()
