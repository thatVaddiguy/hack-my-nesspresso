"""Nespresso Hub: REST API + dashboard.

    python -m nespresso_hub.server --demo                    # simulated Expert, seeded history
    python -m nespresso_hub.server --address AA:BB:..:FF     # real machine over Bluetooth
    open http://127.0.0.1:8077
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import protocol as P
from .simulator import SimulatedMachine, seed_history
from .store import Store

log = logging.getLogger("nespresso_hub")
DASHBOARD = Path(__file__).resolve().parent.parent / "dashboard"

HUB_DEFAULTS = {
    "poll_seconds": 30,
    "capsule_price": 0.85,
    "descale_every_cups": 300,
    "container_capacity": 12,
    "tank_capacity_ml": 1100,
}


class Hub:
    def __init__(self, machine, store: Store, demo: bool):
        self.machine = machine
        self.store = store
        self.demo = demo
        self.snapshot: dict | None = None
        self.connected = False
        self.last_error: str | None = None
        self._prev: P.Status | None = None
        self._pending_recipe: tuple[str, float] | None = None
        self._task: asyncio.Task | None = None
        machine.on_status = self.on_status

    def settings(self) -> dict:
        return {k: type(v)(self.store.get(k, v)) for k, v in HUB_DEFAULTS.items()}

    # ---------------------------------------------------------- event logic
    def on_status(self, st: P.Status) -> None:
        prev = self._prev
        self._prev = st
        if self.snapshot:
            self.snapshot["status"].update({k: getattr(st, k) for k in
                                            ("state", "state_code", "water_tank_empty", "descaling_needed",
                                             "capsule_container_full", "error_present")})
            self.snapshot["status"]["alerts"] = st.alerts
        if prev is None:
            return
        if st.state == "brewing" and prev.state != "brewing":
            recipe = "at_machine"
            if self._pending_recipe and time.time() - self._pending_recipe[1] < 20:
                recipe = self._pending_recipe[0]
            self._pending_recipe = None
            self.store.add("brew", recipe)
        if st.state == "descaling" and prev.state != "descaling":
            self.store.add("descale")
        for attr, kind in (("water_tank_empty", "tank_empty"),
                           ("capsule_container_full", "container_full"),
                           ("error_present", "error")):
            if getattr(st, attr) and not getattr(prev, attr):
                self.store.add(kind)

    async def poll_once(self) -> None:
        try:
            if not self.connected:
                await self.machine.connect()
                self.connected = True
            snap = await self.machine.snapshot()
            self.snapshot = snap
            self.last_error = None
            s = snap["status"]
            st = P.Status(**{k: v for k, v in s.items() if k in P.Status.__dataclass_fields__})
            self.on_status(st)
            if snap.get("capsule_counter") is not None:
                self.store.set("last_counter", snap["capsule_counter"])
        except Exception as e:  # BLE drops are normal; reconnect next round
            log.warning("poll failed: %s", e)
            self.last_error = str(e)
            self.connected = False

    async def run(self) -> None:
        while True:
            await self.poll_once()
            await asyncio.sleep(2 if self.demo else self.settings()["poll_seconds"])

    # ---------------------------------------------------------- advice
    def recommendations(self, usage: dict) -> list[dict]:
        tips: list[dict] = []
        snap = self.snapshot or {}
        st = snap.get("status", {})
        cfg = self.settings()
        caps = snap.get("capabilities", {})

        def tip(level, title, body):
            tips.append({"level": level, "title": title, "body": body})

        if st.get("descaling_needed"):
            tip("critical", "Descale now", "The machine is flagging descaling. Scale buildup lowers brew "
                "temperature and flow; run the descaling program with a Nespresso descaling kit.")
        since = usage.get("cups_since_descale")
        if since is not None and since >= cfg["descale_every_cups"] * 0.8:
            tip("warning", "Descale soon",
                f"{since} cups since the last descale logged by the hub (your threshold: {cfg['descale_every_cups']}).")
        if since is None:
            tip("info", "Log your next descale", "The hub records a descale automatically when the machine enters "
                "its descaling program; until then 'cups since descale' is unknown.")
        if st.get("water_tank_empty"):
            tip("warning", "Refill the water tank", "Use fresh, cold water. Filtered water reduces scale.")
        if st.get("capsule_container_full"):
            tip("warning", "Empty the capsule container", "Recycle the aluminium capsules via Nespresso's recycling bags.")
        wh = snap.get("water_hardness")
        if caps.get("water_hardness"):
            if wh is None:
                tip("info", "Set water hardness", "Not readable yet. Test your tap water with the strip in the box.")
            else:
                tip("info", f"Water hardness is {P.WATER_HARDNESS.get(wh, wh)}",
                    "Match it to the test strip. Too low = scale builds before the descale alert fires; too high = "
                    "descale alerts come earlier than needed.")
        avg = usage.get("avg_per_day") or 0
        if avg:
            monthly = avg * 30 * cfg["capsule_price"]
            tip("info", f"≈ {avg * 30:.0f} capsules / month", f"About {monthly:.0f} at {cfg['capsule_price']:.2f} per "
                "capsule. Order before you run out - the hub shows your daily rate.")
        te = usage.get("tank_empty_events", 0)
        if te >= 6:
            tip("info", "Tank runs dry often", f"{te} empty-tank alerts in {usage['days']} days. Topping up after the "
                "morning rush avoids a mid-brew stop.")
        if caps.get("brew_over_ble") and usage.get("avg_first_cup_hour"):
            h = usage["avg_first_cup_hour"]
            tip("info", "Pre-heat before your first cup",
                f"Your first cup is usually around {int(h):02d}:{int((h % 1) * 60):02d}. A scheduled wake/brew from "
                "the hub can have the machine ready.")
        if not caps.get("brew_over_ble"):
            tip("info", "This model is monitor-only", "Remote brewing over Bluetooth is not supported on this model; "
                "status, counters and water hardness still work.")
        return tips


class Hardness(BaseModel):
    level: int = Field(ge=0, le=4)


class CapsuleCount(BaseModel):
    count: int = Field(ge=0, le=1000)


class Brew(BaseModel):
    recipe: str
    temperature: str = "medium"


class CustomBrew(BaseModel):
    coffee_ml: int = Field(ge=P.CUSTOM_COFFEE_ML[0], le=P.CUSTOM_COFFEE_ML[1])
    water_ml: int = Field(ge=P.CUSTOM_WATER_ML[0], le=P.CUSTOM_WATER_ML[1])
    temperature: str = "medium"


class HubSettings(BaseModel):
    poll_seconds: int | None = Field(None, ge=5, le=600)
    capsule_price: float | None = Field(None, ge=0, le=10)
    descale_every_cups: int | None = Field(None, ge=50, le=2000)
    container_capacity: int | None = Field(None, ge=1, le=50)
    tank_capacity_ml: int | None = Field(None, ge=100, le=3000)


def create_app(hub: Hub, start_loop: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app):
        if start_loop:
            hub._task = asyncio.create_task(hub.run())
        yield
        if hub._task:
            hub._task.cancel()
        await hub.machine.disconnect()

    app = FastAPI(title="Nespresso Hub", lifespan=lifespan)

    def need_machine():
        if not hub.connected:
            raise HTTPException(503, f"Machine not connected: {hub.last_error or 'connecting'}")

    @app.get("/api/state")
    async def state():
        return {"demo": hub.demo, "connected": hub.connected, "error": hub.last_error,
                "machine": hub.snapshot, "hub": hub.settings(),
                "water_hardness_levels": P.WATER_HARDNESS,
                "custom_limits": {"coffee_ml": P.CUSTOM_COFFEE_ML, "water_ml": P.CUSTOM_WATER_ML}}

    @app.get("/api/usage")
    async def usage(days: int = 30):
        u = hub.store.usage(max(7, min(days, 365)))
        return {**u, "recommendations": hub.recommendations(u)}

    @app.post("/api/settings/water_hardness")
    async def set_hardness(body: Hardness):
        need_machine()
        await hub.machine.set_water_hardness(body.level)
        await hub.poll_once()
        return {"ok": True, "level": body.level}

    @app.post("/api/settings/capsule_counter")
    async def set_counter(body: CapsuleCount):
        need_machine()
        await hub.machine.set_capsule_counter(body.count)
        await hub.poll_once()
        return {"ok": True}

    @app.post("/api/brew")
    async def brew(body: Brew):
        need_machine()
        try:
            recipe = P.Recipe[body.recipe.upper()]
            temp = P.Temperature[body.temperature.upper()]
        except KeyError:
            raise HTTPException(400, "unknown recipe or temperature")
        hub._pending_recipe = (body.recipe.lower(), time.time())
        try:
            return await hub.machine.brew(recipe, temp)
        except RuntimeError as e:
            raise HTTPException(409, str(e))

    @app.post("/api/brew/custom")
    async def brew_custom(body: CustomBrew):
        need_machine()
        hub._pending_recipe = ("custom", time.time())
        try:
            return await hub.machine.brew_custom(body.coffee_ml, body.water_ml,
                                                 P.Temperature[body.temperature.upper()])
        except (RuntimeError, KeyError) as e:
            raise HTTPException(409, str(e))

    @app.post("/api/stop")
    async def stop():
        need_machine()
        return await hub.machine.stop()

    @app.post("/api/hub")
    async def hub_settings(body: HubSettings):
        for k, v in body.model_dump(exclude_none=True).items():
            hub.store.set(k, v)
        return hub.settings()

    @app.post("/api/maintenance/{kind}")
    async def log_maintenance(kind: str):
        if kind not in ("descale", "tank_refill", "container_emptied"):
            raise HTTPException(400, "unknown maintenance kind")
        hub.store.add(kind)
        return {"ok": True}

    @app.get("/api/discover")
    async def discover():
        if hub.demo:
            return {"ble": [{"address": hub.machine.address, "name": "Expert_SIMULATED",
                             "model": hub.machine.model.name, "rssi": -48}]}
        from .ble import scan
        from dataclasses import asdict
        return {"ble": [asdict(f) for f in await scan(6)]}

    @app.get("/")
    async def index():
        return FileResponse(DASHBOARD / "index.html")

    return app


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true", help="simulated machine with seeded history")
    ap.add_argument("--demo-model", default="expert", choices=list(P.MODELS))
    ap.add_argument("--address", help="BLE address (from `python -m nespresso_hub.ble scan`)")
    ap.add_argument("--model", default="next", choices=list(P.MODELS))
    ap.add_argument("--seed", help="32-hex pairingKey from your Nespresso account (optional)")
    ap.add_argument("--db", default=os.path.expanduser("~/.nespresso_hub/usage.db"))
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8077)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO)

    if a.demo:
        store = Store(a.db.replace("usage.db", "demo.db"))
        if not store.get("demo_seeded"):
            seed_history(store)
        machine = SimulatedMachine(a.demo_model)
    elif a.address:
        from .ble import NespressoBLE
        store = Store(a.db)
        machine = NespressoBLE(a.address, a.model, a.seed)
    else:
        ap.error("pass --demo or --address")

    import uvicorn
    uvicorn.run(create_app(Hub(machine, store, a.demo)), host=a.host, port=a.port)


if __name__ == "__main__":
    main()
