"""A fake machine with the same interface as NespressoBLE, for demo mode.

It speaks real protocol bytes internally (status frames are encoded and then
decoded through protocol.py), so the dashboard exercises the same code paths.
"""
from __future__ import annotations

import asyncio
import random
import time
from dataclasses import asdict
from datetime import datetime, timedelta

from . import protocol as P


class SimulatedMachine:
    def __init__(self, model_key: str = "expert"):
        self.address = "SIM:00:00:00:00:01"
        self.model_key = model_key
        self.model = P.MODELS[model_key]
        self.state = 2  # ready
        self.water_hardness = 3
        self.capsules = 412
        self.descaling_needed = False
        self.tank_empty = False
        self.container_full = False
        self.slider_closed = True
        self.on_status = None
        self._brewing_task = None

    async def connect(self):
        pass

    async def disconnect(self):
        pass

    def _status_bytes(self) -> bytes:
        if self.model.family == P.Family.ORIGINAL:
            b0 = 0x40 | (0x04 if self.descaling_needed else 0) | (0x01 if self.tank_empty else 0)
            b1 = (0x40 if self.container_full else 0) | (self.state & 0x0F)
            stock = 1023  # tracking off
            return bytes([b0, b1, (stock >> 3) & 0x7F, (stock & 0x07) << 5, 0x80, 0, 0, 0])
        b0 = 0x40 | (0x04 if self.descaling_needed else 0) | (0x01 if self.tank_empty else 0)
        b1 = 0x80 | (0x40 if self.container_full else 0) | (self.state & 0x0F)
        return bytes([b0, b1, self.state & 0xF0, 0, 0x01, 0, 0, 0])

    def _status(self) -> P.Status:
        if self.model.family == P.Family.ORIGINAL:
            return P.decode_original_status(self._status_bytes(), bytes([0x02 if self.slider_closed else 0]))
        return P.decode_vertuo_status(self._status_bytes())

    async def snapshot(self) -> dict:
        st = self._status()
        info = bytes.fromhex("01f4012c01f5" + "4e2a" + "d4f51e9a3c01")
        return {
            "address": self.address,
            "model_key": self.model_key,
            "model": self.model.name,
            "capabilities": asdict(self.model),
            "status": {**asdict(st), "alerts": st.alerts},
            "info": asdict(P.decode_machine_info(info)),
            "serial": "23222EXPf2001582072" if self.model_key == "expert" else "23222CV1f2001582072",
            "capsule_counter": self.capsules if self.model.capsule_counter else None,
            "capsule_stock": st.capsule_stock,
            "water_hardness": self.water_hardness if self.model.water_hardness else None,
            "raw": {"status": self._status_bytes().hex()},
        }

    def _emit(self):
        if self.on_status:
            self.on_status(self._status())

    async def _run_brew(self, seconds: float):
        self.state = 4
        self._emit()
        await asyncio.sleep(seconds)
        self.capsules += 1
        self.state = 2
        self._emit()

    async def brew(self, recipe: P.Recipe, temperature: P.Temperature = P.Temperature.MEDIUM) -> dict:
        if not self.model.brew_over_ble:
            raise RuntimeError(f"{self.model.name} does not accept brew commands over BLE")
        frame = P.brew_command(recipe, temperature)
        self._brewing_task = asyncio.create_task(self._run_brew(4))
        return {"sent": frame.hex(), "simulated": True}

    async def brew_custom(self, coffee_ml: int, water_ml: int, temperature=P.Temperature.MEDIUM) -> dict:
        if not self.model.custom_recipe:
            raise RuntimeError(f"{self.model.name} has no custom recipe over BLE")
        P.custom_recipe_command(coffee_ml, water_ml)
        return await self.brew(P.Recipe.CUSTOM, temperature)

    async def stop(self) -> dict:
        if self._brewing_task:
            self._brewing_task.cancel()
        self.state = 2
        self._emit()
        return {"sent": P.STOP_BREW.hex(), "simulated": True}

    async def ambient(self, every: tuple[float, float] = (45, 120)):
        """Demo liveliness: someone brews at the machine every minute or two,
        and the tank occasionally runs dry and gets refilled."""
        rng = random.Random()
        while True:
            await asyncio.sleep(rng.uniform(*every))
            if self.state != 2:
                continue
            self.state = 1  # heating up
            self._emit()
            await asyncio.sleep(3)
            await self._run_brew(rng.uniform(6, 12))
            if rng.random() < 0.15:
                self.tank_empty = True
                self._emit()
                await asyncio.sleep(rng.uniform(15, 30))
                self.tank_empty = False
                self._emit()

    async def set_water_hardness(self, level: int):
        P.water_hardness_command(level)
        self.water_hardness = level

    async def set_capsule_counter(self, count: int):
        P.capsule_counter_command(count)
        self.capsules = count


def seed_history(store, days: int = 60, seed: int = 7) -> None:
    """Plausible two-person household: weekday morning rush, weekend lattes."""
    rng = random.Random(seed)
    now = datetime.now()
    rows = []
    recipes = ["espresso", "lungo", "ristretto", "americano", "hot_water", "at_machine"]
    weights = [34, 28, 10, 12, 4, 12]
    descale_day = now - timedelta(days=41)
    for d in range(days, -1, -1):
        day = (now - timedelta(days=d)).replace(hour=0, minute=0, second=0, microsecond=0)
        weekend = day.weekday() >= 5
        slots = [(7.1, .9), (7.6, .7), (13.2, .45), (15.5, .35)] if not weekend else \
                [(9.3, .9), (10.1, .7), (14.8, .5), (16.5, .3)]
        for hour, p in slots:
            if rng.random() < p:
                ts = day + timedelta(hours=hour + rng.gauss(0, .35))
                if ts < now:
                    rows.append((ts.timestamp(), "brew", rng.choices(recipes, weights)[0], None))
        if rng.random() < 0.06:
            rows.append(((day + timedelta(hours=8)).timestamp(), "tank_empty", None, None))
        if rng.random() < 0.08:
            rows.append(((day + timedelta(hours=8.2)).timestamp(), "container_full", None, None))
        if day.date() == descale_day.date():
            rows.append(((day + timedelta(hours=19)).timestamp(), "descale", None, None))
    store.add_many(rows)
    store.set("demo_seeded", time.time())
