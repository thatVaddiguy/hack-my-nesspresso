"""Nespresso BLE protocol: UUIDs, model detection, decoders and command encoders.

Pure functions only (no Bluetooth I/O) so everything here is unit-testable.

Sources (community reverse engineering, not official Nespresso docs):
  * renaudallard/homeassistant_nespresso_smart  - decompiled Nespresso Smart app
  * bulldog5046/ha_nespresso_integration         - Expert / Prodigio over BLE
  * farminf gist / fsalomon nespresso-expert-ble - Expert brew frames
See docs/PROTOCOL.md for the full write-up and caveats.
"""
from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass, field
from enum import IntEnum

# --------------------------------------------------------------------------- UUIDs
VENUS_BASE = "-f22a-11e3-9daa-0002a5d5c51b"
BARISTA_BASE = "-0253-11e7-93ae-92361f002671"


def _v(short: str) -> str:
    return f"06aa{short}{VENUS_BASE}"


class UUID:
    # Discovery services (advertised)
    SVC_VENUS = _v("1910")    # Vertuo Next family + Expert/Prodigio
    SVC_BARISTA = f"65241910{BARISTA_BASE}"
    SVC_VMINI = "96600100-526e-4676-a11a-af1eb848165b"  # Vertuo Up / Mini

    PROFILE_VERSION = _v("3a11")
    MACHINE_STATUS = _v("3a12")      # R/N, 8 bytes
    ERROR_SELECTION = _v("3a13")     # W
    CAPSULE_COUNTER = _v("3a15")     # R/W, 2 bytes BE
    WIFI_SETUP = _v("3a19")          # W
    MACHINE_INFO = _v("3a21")        # R, versions + MAC
    MACHINE_PARAMS = _v("3a22")      # R/N, slider bit
    ERROR_INFO = _v("3a23")          # R
    WIFI_CURRENT = _v("3a29")        # R, 60-byte record
    SERIAL = _v("3a31")              # R, UTF-8
    AUTH_KEY = _v("3a41")            # R/W, 8-byte CMID
    COMMAND_REQUEST = _v("3a42")     # W
    USER_SETTINGS = _v("3a44")       # R/W, water hardness
    WIFI_SCAN_RESULT = _v("3a49")
    PAIRING_STATE = _v("3a51")       # R/N, CMID_TYPE
    COMMAND_RESPONSE = _v("3a52")    # R/N
    TX_LEVEL = _v("3a61")            # W
    MARKET_NAME = _v("3a79")         # R


# ------------------------------------------------------------------ model catalog
class Family(str):
    VERTUO = "vertuo"        # Vertuo Next/Pop/Pop+/Lattissima/Creatista
    ORIGINAL = "original"    # Expert, Prodigio (Venus GATT, Original status layout)
    BARISTA = "barista"      # Barista recipe maker (own GATT)
    VMINI = "vmini"          # Vertuo Up / Mini (own GATT, token auth)


@dataclass(frozen=True)
class Model:
    name: str
    family: str
    brew_over_ble: bool = False
    temperature: bool = False
    custom_recipe: bool = False
    capsule_counter: bool = False
    water_hardness: bool = True
    milk: bool = False
    wifi: bool = False
    recipes: tuple[str, ...] = ()


ORIGINAL_RECIPES = ("ristretto", "espresso", "lungo", "hot_water", "americano")

# Platform codes appear in the BLE name and serial (e.g. CV2_5443B29C51B2).
MODELS: dict[str, Model] = {
    "expert": Model("Expert / Expert&Milk", Family.ORIGINAL, brew_over_ble=True, temperature=True,
                    custom_recipe=True, capsule_counter=True, recipes=ORIGINAL_RECIPES),
    "prodigio": Model("Prodigio", Family.ORIGINAL, brew_over_ble=True, capsule_counter=True,
                      recipes=("ristretto", "espresso", "lungo")),
    "next": Model("Vertuo Next", Family.VERTUO, brew_over_ble=True, capsule_counter=True,
                  wifi=True, recipes=ORIGINAL_RECIPES),
    "pop": Model("Vertuo Pop", Family.VERTUO),
    "popplus": Model("Vertuo Pop+", Family.VERTUO, wifi=True),
    "lattissima": Model("Vertuo Lattissima", Family.VERTUO, milk=True, wifi=True),
    "creatista": Model("Vertuo Creatista", Family.VERTUO, milk=True, wifi=True),
    "up": Model("Vertuo Up / Mini", Family.VMINI, water_hardness=False, wifi=True),
    "barista": Model("Barista", Family.BARISTA, water_hardness=False),
}
PLATFORM_CODES = {
    "CV1": "next", "DV1": "next", "CV3": "next", "DV3": "next",
    "CV2": "pop", "DV2": "pop", "CV6": "popplus", "DV6": "popplus",
    "DV5": "lattissima", "CV5": "creatista",
    "MC1": "up", "MD1": "up", "MC2": "up", "MD2": "up",
    "W10": "barista", "W11": "barista",
}


def identify(name: str | None, service_uuids: list[str] | None = None) -> str | None:
    """Return a MODELS key for a BLE advertisement, or None if not a Nespresso."""
    n = (name or "").upper()
    svcs = {s.lower() for s in (service_uuids or [])}
    if "EXPERT" in n:
        return "expert"
    if "PRODIGIO" in n:
        return "prodigio"
    for code, key in PLATFORM_CODES.items():
        if re.search(rf"(^|[_\W]){code}([_\W]|$)", n):
            return key
    if UUID.SVC_BARISTA in svcs:
        return "barista"
    if UUID.SVC_VMINI in svcs:
        return "up"
    if UUID.SVC_VENUS in svcs or "VERTUO" in n or "NESPRESSO" in n:
        return "next"  # Venus family, exact variant unknown
    return None


# --------------------------------------------------------------------- enums
class PairingState(IntEnum):
    NONE = 0
    TEMPORARY = 1
    FINAL = 2
    UNDEFINED = 3
    UNKNOWN = 255


VERTUO_STATES = {
    0: "factory_reset", 1: "heating_up", 2: "ready", 3: "descaling_ready", 4: "brewing",
    5: "cleaning", 6: "descaling", 7: "emptying", 8: "error", 9: "power_save",
    10: "cooldown", 11: "service_mode", 12: "standby", 13: "updating", 14: "rinsing",
    17: "capsule_reading", 18: "descale_sequence_decoding", 19: "tank_empty",
    20: "descaling_paused", 21: "initialization", 22: "rinsing_ready", 23: "maintenance_menu",
    26: "cleaning_paused", 33: "emptying_ready", 34: "cleaning_ready",
    35: "ready_old_capsule", 36: "rinsing_paused",
}
ORIGINAL_STATES = {
    0: "reset", 1: "heating_up", 2: "ready", 3: "descaling_ready", 4: "brewing",
    5: "advanced_selection_menu", 6: "descaling", 7: "steam_out", 8: "error",
    9: "power_save", 10: "overheat", 11: "diagnostic_mode", 12: "ble_settings",
    13: "factory_reset", 14: "water_hardness_settings", 15: "standby_delay_settings",
}
WATER_HARDNESS = {
    0: "Very soft (0)", 1: "Soft (1)", 2: "Medium (2)", 3: "Hard (3)", 4: "Very hard (4)",
}


class Temperature(IntEnum):
    MEDIUM = 0x00
    LOW = 0x01
    HIGH = 0x02


class Recipe(IntEnum):
    RISTRETTO = 0x00
    ESPRESSO = 0x01
    LUNGO = 0x02
    HOT_WATER = 0x04
    AMERICANO = 0x05
    CUSTOM = 0x07


# ------------------------------------------------------------------ decoders
@dataclass
class Status:
    state: str
    state_code: int
    pairing: str
    water_tank_empty: bool = False
    descaling_needed: bool = False
    capsule_container_full: bool = False
    cleaning_needed: bool = False
    error_present: bool = False
    milk_frother_running: bool = False
    brewing_unit_closed: bool | None = None
    power_save: bool = False
    capsule_stock: int | None = None      # Original line only
    capsule_stock_low: bool = False
    slider_closed: bool | None = None
    raw: str = ""

    @property
    def alerts(self) -> list[str]:
        out = []
        if self.water_tank_empty:
            out.append("Water tank empty")
        if self.descaling_needed:
            out.append("Descaling needed")
        if self.capsule_container_full:
            out.append("Used-capsule container full")
        if self.cleaning_needed:
            out.append("Cleaning needed")
        if self.error_present:
            out.append("Machine reports an error")
        if self.capsule_stock_low:
            out.append("Capsule stock low")
        return out


def decode_vertuo_status(b: bytes) -> Status:
    """Vertuo Next family, 06AA3A12, LSB-first bit numbering."""
    b = bytes(b) + bytes(max(0, 8 - len(b)))
    code = (b[1] & 0x0F) | (b[2] & 0xF0)
    return Status(
        state=VERTUO_STATES.get(code, f"unknown_{code}"),
        state_code=code,
        pairing=_pairing_name((b[0] >> 5) & 0x03),
        water_tank_empty=bool(b[0] & 0x01),
        cleaning_needed=bool(b[0] & 0x02),
        descaling_needed=bool(b[0] & 0x04),
        error_present=bool(b[0] & 0x10),
        milk_frother_running=bool(b[1] & 0x10),
        capsule_container_full=bool(b[1] & 0x40),
        brewing_unit_closed=bool(b[1] & 0x80),
        power_save=b[4] == 0x00,
        raw=b.hex(),
    )


def decode_original_status(b: bytes, params: bytes = b"") -> Status:
    """Expert/Prodigio, 06AA3A12 + byte 0 of 06AA3A22, MSB-first bit numbering."""
    b = bytes(b) + bytes(max(0, 5 - len(b)))
    code = b[1] & 0x0F
    stock = ((b[2] & 0x7F) << 3) | (b[3] >> 5)
    return Status(
        state=ORIGINAL_STATES.get(code, f"unknown_{code}"),
        state_code=code,
        pairing=_pairing_name((b[0] & 0x60) >> 5),
        error_present=bool(b[0] & 0x10),
        descaling_needed=bool(b[0] & 0x04),
        water_tank_empty=bool(b[0] & 0x01),
        capsule_container_full=bool(b[1] & 0x40),
        capsule_stock_low=bool(b[2] & 0x80),
        capsule_stock=None if stock > 1000 else stock,
        slider_closed=bool(params[0] & 0x02) if params else None,
        power_save=code == 9,
        raw=b.hex() + ("|" + params.hex() if params else ""),
    )


def _pairing_name(v: int) -> str:
    try:
        return PairingState(v).name.lower()
    except ValueError:
        return "unknown"


@dataclass
class MachineInfo:
    hardware: str
    bootloader: str
    firmware: str
    connectivity: str
    mac: str | None


def decode_machine_info(b: bytes) -> MachineInfo:
    def u16(i: int) -> int:
        return int.from_bytes(b[i:i + 2], "big") if len(b) >= i + 2 else 0

    def mm(v: int) -> str:
        return f"{v // 100}.{v % 100}"

    c = u16(6)
    mac = ":".join(f"{x:02X}" for x in b[8:14]) if len(b) >= 14 else None
    return MachineInfo(mm(u16(0)), mm(u16(2)), mm(u16(4)),
                       f"{c // 10000}.{(c % 10000) // 100}.{c % 100}", mac)


def decode_capsule_counter(b: bytes) -> int | None:
    v = int.from_bytes(b[:2], "big") if len(b) >= 2 else None
    return None if v in (None, 0xFFFF) else v


def decode_water_hardness(b: bytes) -> int | None:
    return b[2] if len(b) >= 3 and b[2] <= 4 else None


def decode_serial(b: bytes) -> str:
    return bytes(b).split(b"\x00")[0].decode("utf-8", errors="replace").strip()


@dataclass
class CommandResponse:
    cmd: int
    sub: int
    payload: bytes
    more: bool  # success/failure codes in payload are not documented; keep raw


def decode_command_response(b: bytes) -> CommandResponse:
    if len(b) < 3:
        return CommandResponse(b[0] if b else 0, 0, b"", False)
    n = b[2] & 0x1F
    return CommandResponse(b[0], b[1], bytes(b[3:3 + n]), bool(b[2] & 0x80))


# ------------------------------------------------------------------ encoders
def brew_command(recipe: Recipe, temperature: Temperature = Temperature.MEDIUM) -> bytes:
    """10-byte brew frame for 06AA3A42 (Expert, Prodigio, Vertuo Next)."""
    return bytes([0x03, 0x05, 0x07, 0x04, 0, 0, 0, 0, int(temperature), int(recipe)])


STOP_BREW = bytes([0x03, 0x06, 0x01, 0x02])

# Safety rails picked by this project - the machine's real limits are not documented.
CUSTOM_COFFEE_ML = (15, 300)
CUSTOM_WATER_ML = (0, 300)


def custom_recipe_command(coffee_ml: int, water_ml: int) -> bytes:
    """Expert only: define the CUSTOM recipe, then send brew_command(Recipe.CUSTOM)."""
    if not CUSTOM_COFFEE_ML[0] <= coffee_ml <= CUSTOM_COFFEE_ML[1]:
        raise ValueError(f"coffee_ml must be within {CUSTOM_COFFEE_ML}")
    if not CUSTOM_WATER_ML[0] <= water_ml <= CUSTOM_WATER_ML[1]:
        raise ValueError(f"water_ml must be within {CUSTOM_WATER_ML}")
    return bytes([0x01, 0x10, 0x08, 0x00, 0x00, 0x01]) + coffee_ml.to_bytes(2, "big") \
        + b"\x02" + water_ml.to_bytes(2, "big")


def water_hardness_command(level: int) -> bytes:
    if not 0 <= level <= 4:
        raise ValueError("water hardness level must be 0-4")
    return bytes([0xFF, 0xFF, level, 0xFF])  # what the official app writes


def capsule_counter_command(count: int) -> bytes:
    if not 0 <= count <= 1000:
        raise ValueError("capsule count must be 0-1000")
    return count.to_bytes(2, "big")


TX_LEVEL_LOW = b"\x01"


def generate_auth_key(seed: str | None = None) -> bytes:
    """8-byte CMID the way the official app derives it: '8' + 15 hex chars of a seed.

    seed = the 32-hex `pairingKey` from your Nespresso account if you want to share
    the app's existing pairing slot; otherwise a fresh random one is made.
    Machines have a limited number of pairing slots - store and reuse the key.
    """
    if seed is None:
        seed = hashlib.sha1(str(uuid.uuid4()).encode()).hexdigest()[:32]
    seed = seed.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{15,}", seed):
        raise ValueError("seed must be hex")
    return bytes.fromhex("8" + seed[:15])
