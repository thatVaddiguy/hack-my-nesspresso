import time

import pytest
from fastapi.testclient import TestClient

from nespresso_hub import protocol as P
from nespresso_hub.server import Hub, create_app
from nespresso_hub.simulator import SimulatedMachine, seed_history
from nespresso_hub.store import Store


def test_identify_models():
    assert P.identify("Expert&Milk_12345ABCD") == "expert"
    assert P.identify("Prodigio_12345ABCD") == "prodigio"
    assert P.identify("CV2_5443B29C51B2") == "pop"
    assert P.identify("Vertuo_CV5_78421CC0B0EE") == "creatista"
    assert P.identify("DV1_AABBCC") == "next"
    assert P.identify(None, [P.UUID.SVC_VMINI]) == "up"
    assert P.identify(None, [P.UUID.SVC_BARISTA.upper()]) == "barista"
    assert P.identify("JBL Flip 5") is None


def test_expert_status_worked_example():
    # From renaudallard docs: Expert fw 5.0 -> ready, FINAL pairing, descaling needed, tracking off
    s = P.decode_original_status(bytes.fromhex("44027fec80000000"), b"\x02")
    assert s.state == "ready"
    assert s.pairing == "final"
    assert s.descaling_needed
    assert s.capsule_stock is None
    assert s.slider_closed is True
    assert "Descaling needed" in s.alerts


def test_vertuo_status_bits():
    s = P.decode_vertuo_status(bytes([0x01 | 0x04 | 0x40, 0x40 | 0x80 | 0x04, 0x00, 0, 0x01, 0, 0, 0]))
    assert s.state == "brewing"
    assert s.water_tank_empty and s.descaling_needed and s.capsule_container_full
    assert s.pairing == "final"
    assert not s.power_save
    # high-nibble state from byte 2: 0x23 = 35 ready_old_capsule
    assert P.decode_vertuo_status(bytes([0, 0x03, 0x20, 0, 1])).state == "ready_old_capsule"


def test_brew_frames_match_gist():
    assert P.brew_command(P.Recipe.ESPRESSO, P.Temperature.LOW).hex() == "03050704000000000101"
    assert P.brew_command(P.Recipe.RISTRETTO).hex() == "03050704000000000000"
    assert P.brew_command(P.Recipe.LUNGO, P.Temperature.HIGH).hex() == "03050704000000000202"


def test_settings_encoders():
    assert P.water_hardness_command(3) == b"\xff\xff\x03\xff"
    with pytest.raises(ValueError):
        P.water_hardness_command(5)
    assert P.capsule_counter_command(300) == b"\x01\x2c"
    assert P.decode_capsule_counter(b"\xff\xff") is None
    assert P.decode_capsule_counter(b"\x01\x2c") == 300
    assert P.custom_recipe_command(40, 100).hex() == "0110080000010028020064"


def test_auth_key_derivation():
    assert P.generate_auth_key("92d51b90e2bea6cd77f3fd7107907e2c").hex() == "892d51b90e2bea6c"
    assert P.generate_auth_key("a1b2c3d4e5f60718293a4b5c6d7e8f90").hex() == "8a1b2c3d4e5f6071"
    k = P.generate_auth_key()
    assert len(k) == 8 and k.hex()[0] == "8"


def test_machine_info():
    i = P.decode_machine_info(bytes.fromhex("01f4012c01f54e2ad4f51e9a3c01"))
    assert (i.hardware, i.bootloader, i.firmware) == ("5.0", "3.0", "5.1")
    assert i.connectivity == "2.0.10"
    assert i.mac == "D4:F5:1E:9A:3C:01"


@pytest.fixture
def client(tmp_path):
    store = Store(tmp_path / "t.db")
    seed_history(store, days=20)
    hub = Hub(SimulatedMachine("expert"), store, demo=True)
    with TestClient(create_app(hub, start_loop=False)) as c:
        import asyncio
        asyncio.run(hub.poll_once())
        yield c, hub


def test_api_flow(client):
    c, hub = client
    st = c.get("/api/state").json()
    assert st["connected"] and st["machine"]["model"].startswith("Expert")
    u = c.get("/api/usage?days=30").json()
    assert u["total_in_range"] > 10 and len(u["per_day"]) == 30
    assert u["recommendations"]
    assert c.post("/api/settings/water_hardness", json={"level": 1}).json()["level"] == 1
    assert c.get("/api/state").json()["machine"]["water_hardness"] == 1
    assert c.post("/api/settings/water_hardness", json={"level": 9}).status_code == 422
    r = c.post("/api/brew", json={"recipe": "lungo", "temperature": "high"}).json()
    assert r["sent"] == "03050704000000000202"
    assert c.post("/api/brew", json={"recipe": "mocha"}).status_code == 400


def test_brew_transition_logged(tmp_path):
    store = Store(tmp_path / "e.db")
    hub = Hub(SimulatedMachine("next"), store, demo=True)
    ready = P.decode_vertuo_status(bytes([0x40, 0x82, 0, 0, 1]))
    brewing = P.decode_vertuo_status(bytes([0x41, 0x84, 0, 0, 1]))
    hub._pending_recipe = ("espresso", time.time())
    hub.on_status(ready)
    hub.on_status(brewing)
    hub.on_status(brewing)
    kinds = [(k, d) for _, k, d, _ in store.events(0)]
    assert kinds == [("brew", "espresso"), ("tank_empty", None)]


def test_live_events_published(tmp_path):
    import asyncio

    async def go():
        hub = Hub(SimulatedMachine("expert"), Store(tmp_path / "l.db"), demo=True)
        hub._loop = asyncio.get_running_loop()
        q = hub.subscribe()
        await hub.poll_once()
        await hub.machine.brew(P.Recipe.ESPRESSO)
        await asyncio.sleep(0.05)
        kinds = []
        while not q.empty():
            kinds.append(q.get_nowait())
        hub.unsubscribe(q)
        return kinds, hub.store.usage(7)

    kinds, usage = asyncio.run(go())
    assert "state" in kinds and "usage" in kinds
    assert usage["today"] == 1
    assert usage["recent"][0]["kind"] == "brew"


def test_friendly_errors():
    from nespresso_hub.ble import friendly_error
    assert "D-Bus" in friendly_error(FileNotFoundError(2, "No such file or directory"))
    assert "adapter" in friendly_error(Exception("No Bluetooth adapters found."))
    assert friendly_error(Exception("weird")) == "weird"
