"""Nespresso Hub: live REST/SSE API + dashboard.

    python -m nespresso_hub.server --demo            # simulated Expert, seeded + live activity
    python -m nespresso_hub.server                   # real machine, auto-discovered over Bluetooth
    python -m nespresso_hub.server --address AA:BB:..:FF --model expert

Every option can also come from the environment (for Docker):
    NESPRESSO_DEMO=1  NESPRESSO_ADDRESS=auto  NESPRESSO_MODEL=expert  NESPRESSO_SEED=<hex>
    NESPRESSO_DATA=/data  HOST=0.0.0.0  PORT=8077

Pages: /  (full dashboard)   /kiosk  (full-screen, read-only, for a wall monitor)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import protocol as P
from .simulator import SimulatedMachine, seed_history
from .ble import friendly_error
from .store import Store

log = logging.getLogger("nespresso_hub")
DASHBOARD = Path(os.environ.get("NESPRESSO_DASHBOARD", Path(__file__).resolve().parent.parent / "dashboard"))

HUB_DEFAULTS = {
    "poll_seconds": 30,
    "capsule_price": 0.85,
    "descale_every_cups": 300,
    "container_capacity": 12,
    "tank_capacity_ml": 1100,
}
STATUS_LIVE_FIELDS = ("state", "state_code", "water_tank_empty", "descaling_needed",
                      "capsule_container_full", "cleaning_needed", "error_present", "milk_frother_running")


class Hub:
    def __init__(self, machine, store: Store, demo: bool):
        self.machine = machine
        self.store = store
        self.demo = demo
        self.snapshot: dict | None = None
        self.connected = False
        self.last_error: str | None = None
        self.updated_at: float | None = None
        self._prev: P.Status | None = None
        self._pending_recipe: tuple[str, float] | None = None
        self._tasks: list[asyncio.Task] = []
        self._subs: set[asyncio.Queue] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        machine.on_status = self.on_status
        machine.on_disconnect = self.on_disconnect

    def settings(self) -> dict:
        return {k: type(v)(self.store.get(k, v)) for k, v in HUB_DEFAULTS.items()}

    # ---------------------------------------------------------- live events
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=64)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)

    def publish(self, kind: str) -> None:
        """kind: 'state' (machine/connection changed) or 'usage' (history changed)."""
        def put():
            for q in list(self._subs):
                try:
                    q.put_nowait(kind)
                except asyncio.QueueFull:
                    pass
        loop = self._loop
        if loop and loop.is_running():
            try:
                if asyncio.get_running_loop() is loop:
                    return put()
            except RuntimeError:
                pass
            loop.call_soon_threadsafe(put)
        else:
            put()

    def state_payload(self) -> dict:
        return {"demo": self.demo, "connected": self.connected, "error": self.last_error,
                "updated_at": self.updated_at, "server_time": time.time(),
                "machine": self.snapshot, "hub": self.settings(),
                "water_hardness_levels": P.WATER_HARDNESS,
                "custom_limits": {"coffee_ml": P.CUSTOM_COFFEE_ML, "water_ml": P.CUSTOM_WATER_ML}}

    def usage_payload(self, days: int = 30) -> dict:
        u = self.store.usage(max(7, min(days, 365)))
        return {**u, "recommendations": self.recommendations(u)}

    # ---------------------------------------------------------- event logic
    def on_disconnect(self) -> None:
        self.connected = False
        self.last_error = "Bluetooth link dropped; reconnecting"
        self.publish("state")

    def on_status(self, st: P.Status) -> None:
        prev = self._prev
        self._prev = st
        self.updated_at = time.time()
        if self.snapshot:
            self.snapshot["status"].update({k: getattr(st, k) for k in STATUS_LIVE_FIELDS})
            self.snapshot["status"]["alerts"] = st.alerts
        usage_changed = False
        if prev is not None:
            if st.state == "brewing" and prev.state != "brewing":
                recipe = "at_machine"
                if self._pending_recipe and time.time() - self._pending_recipe[1] < 20:
                    recipe = self._pending_recipe[0]
                self._pending_recipe = None
                self.store.add("brew", recipe)
                usage_changed = True
            if prev.state == "brewing" and st.state != "brewing" and self._loop:
                # capsule counter has no notify; re-read shortly after a brew finishes
                self._loop.call_soon_threadsafe(lambda: self._tasks.append(
                    asyncio.ensure_future(self._delayed_poll(3))))
            if st.state == "descaling" and prev.state != "descaling":
                self.store.add("descale")
                usage_changed = True
            for attr, kind in (("water_tank_empty", "tank_empty"),
                               ("capsule_container_full", "container_full"),
                               ("error_present", "error")):
                if getattr(st, attr) and not getattr(prev, attr):
                    self.store.add(kind)
                    usage_changed = True
        if prev is None or st != prev:
            self.publish("state")
        if usage_changed:
            self.publish("usage")

    async def _delayed_poll(self, delay: float) -> None:
        await asyncio.sleep(delay)
        await self.poll_once()

    async def poll_once(self) -> None:
        was = (self.connected, json.dumps(self.snapshot, sort_keys=True, default=str))
        try:
            if not self.connected:
                await self.machine.connect()
                self.connected = True
            snap = await self.machine.snapshot()
            self.snapshot = snap
            self.last_error = None
            self.updated_at = time.time()
            s = snap["status"]
            self.on_status(P.Status(**{k: v for k, v in s.items() if k in P.Status.__dataclass_fields__}))
        except Exception as e:  # BLE drops are normal; reconnect next round
            self.last_error = friendly_error(e)
            log.warning("poll failed: %s (%s: %s)", self.last_error, type(e).__name__, e)
            self.connected = False
            try:
                await self.machine.disconnect()
            except Exception:
                pass
        if was != (self.connected, json.dumps(self.snapshot, sort_keys=True, default=str)):
            self.publish("state")

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        while True:
            await self.poll_once()
            delay = 5 if self.demo else self.settings()["poll_seconds"]
            if not self.connected:
                delay = min(delay, 15)  # retry sooner while disconnected
            await asyncio.sleep(delay)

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
        if caps and not caps.get("brew_over_ble"):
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
        hub._loop = asyncio.get_running_loop()
        if start_loop:
            hub._tasks.append(asyncio.create_task(hub.run()))
            if hub.demo and hasattr(hub.machine, "ambient"):
                hub._tasks.append(asyncio.create_task(hub.machine.ambient()))
        yield
        for t in hub._tasks:
            t.cancel()
        try:
            await hub.machine.disconnect()
        except Exception:
            pass

    app = FastAPI(title="Nespresso Hub", lifespan=lifespan)

    def need_machine():
        if not hub.connected:
            raise HTTPException(503, f"Machine not connected: {hub.last_error or 'connecting'}")

    @app.get("/healthz")
    async def healthz():
        return {"ok": True, "connected": hub.connected}

    @app.get("/api/state")
    async def state():
        return hub.state_payload()

    @app.get("/api/usage")
    async def usage(days: int = 30):
        return hub.usage_payload(days)

    @app.get("/api/stream")
    async def stream(request: Request, days: int = 30):
        """Server-Sent Events: `state` on every machine change, `usage` when history changes."""
        q = hub.subscribe()

        async def gen():
            try:
                yield "retry: 3000\n\n"
                yield f"event: state\ndata: {json.dumps(hub.state_payload(), default=str)}\n\n"
                yield f"event: usage\ndata: {json.dumps(hub.usage_payload(days), default=str)}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        kind = await asyncio.wait_for(q.get(), 15)
                    except asyncio.TimeoutError:
                        yield f": ping {time.time():.0f}\n\n"
                        continue
                    kinds = {kind}
                    while not q.empty():  # coalesce bursts
                        kinds.add(q.get_nowait())
                    if "state" in kinds or "usage" in kinds:
                        yield f"event: state\ndata: {json.dumps(hub.state_payload(), default=str)}\n\n"
                    if "usage" in kinds:
                        yield f"event: usage\ndata: {json.dumps(hub.usage_payload(days), default=str)}\n\n"
            finally:
                hub.unsubscribe(q)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/settings/water_hardness")
    async def set_hardness(body: Hardness):
        need_machine()
        await hub.machine.set_water_hardness(body.level)
        await hub.poll_once()
        hub.publish("state")
        return {"ok": True, "level": body.level}

    @app.post("/api/settings/capsule_counter")
    async def set_counter(body: CapsuleCount):
        need_machine()
        await hub.machine.set_capsule_counter(body.count)
        await hub.poll_once()
        hub.publish("state")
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
        hub.publish("usage")
        return hub.settings()

    @app.post("/api/maintenance/{kind}")
    async def log_maintenance(kind: str):
        if kind not in ("descale", "tank_refill", "container_emptied"):
            raise HTTPException(400, "unknown maintenance kind")
        hub.store.add(kind)
        hub.publish("usage")
        return {"ok": True}

    @app.get("/api/discover")
    async def discover():
        if hub.demo:
            return {"ble": [{"address": hub.machine.address, "name": "Expert_SIMULATED",
                             "model": hub.machine.model.name, "rssi": -48}]}
        from dataclasses import asdict

        from .ble import scan
        return {"ble": [asdict(f) for f in await scan(6)]}

    @app.get("/")
    async def index():
        return FileResponse(DASHBOARD / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/kiosk")
    async def kiosk():
        return FileResponse(DASHBOARD / "index.html", headers={"Cache-Control": "no-cache"})

    return app


def _env_bool(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def main() -> None:
    env = os.environ.get
    data_dir = env("NESPRESSO_DATA", os.path.expanduser("~/.nespresso_hub"))
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--demo", action="store_true", default=_env_bool("NESPRESSO_DEMO"),
                    help="simulated machine with seeded history and live activity")
    ap.add_argument("--demo-model", default=env("NESPRESSO_DEMO_MODEL", "expert"), choices=list(P.MODELS))
    ap.add_argument("--address", default=env("NESPRESSO_ADDRESS", "auto"),
                    help="BLE address, or 'auto' to pick the nearest machine (default)")
    ap.add_argument("--model", default=env("NESPRESSO_MODEL") or None, choices=list(P.MODELS),
                    help="override model detection")
    ap.add_argument("--seed", default=env("NESPRESSO_SEED") or None,
                    help="32-hex pairingKey from your Nespresso account (optional)")
    ap.add_argument("--data", default=data_dir, help="folder for usage.db and keys.json")
    ap.add_argument("--host", default=env("HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(env("PORT", "8077")))
    a = ap.parse_args()
    logging.basicConfig(level=env("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    os.environ.setdefault("NESPRESSO_HUB_HOME", a.data)

    if a.demo:
        store = Store(Path(a.data) / "demo.db")
        if not store.get("demo_seeded"):
            seed_history(store)
        machine = SimulatedMachine(a.demo_model)
        log.info("Demo mode: simulated %s", machine.model.name)
    else:
        from . import ble
        ble.KEY_FILE = Path(a.data) / "keys.json"
        store = Store(Path(a.data) / "usage.db")
        machine = ble.NespressoBLE(a.address, a.model, a.seed)
        log.info("Bluetooth mode: address=%s model=%s", a.address, a.model or "auto-detect")

    import uvicorn
    log.info("Dashboard: http://%s:%d/   Kiosk: http://%s:%d/kiosk", a.host, a.port, a.host, a.port)
    uvicorn.run(create_app(Hub(machine, store, a.demo)), host=a.host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
