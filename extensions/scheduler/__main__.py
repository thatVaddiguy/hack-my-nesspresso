"""Scheduled brew with safety interlocks.

    python -m extensions.scheduler run --hub http://localhost:8077 --at "07:05@mon-fri=espresso"
    python -m extensions.scheduler arm        # after placing a cup + capsule (the evening before)
    python -m extensions.scheduler status
    python -m extensions.scheduler run ... --http-port 8099   # POST /arm from a phone shortcut / HA

A schedule only fires if armed within --arm-ttl hours; each arm is good for one brew.
Env: NESPRESSO_HUB_URL  SCHEDULE (space-separated entries)  SCHEDULER_STATE  SCHEDULER_TOKEN
"""
from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import logging
import os
from pathlib import Path

from ..common.hubclient import HubClient
from .schedule import Entry
from .service import Scheduler


def parse_args(argv=None):
    env = os.environ.get
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--state", default=env("SCHEDULER_STATE", os.path.expanduser("~/.nespresso_hub/scheduler.json")))
    ap.add_argument("--arm-ttl", type=float, default=float(env("SCHEDULER_ARM_TTL_H", "14")), help="hours")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--hub", default=env("NESPRESSO_HUB_URL", "http://localhost:8077"))
    r.add_argument("--at", action="append", default=None, help="HH:MM[@days]=recipe[:temp] (repeatable)")
    r.add_argument("--dry-run", action="store_true", help="run every check, never send the brew")
    r.add_argument("--notify", action="append", help="notifier backend(s) for brewed/skipped messages")
    r.add_argument("--http-port", type=int, default=int(env("SCHEDULER_HTTP_PORT", "0")),
                   help="serve /status, POST /arm, POST /disarm (0 = off)")
    r.add_argument("--no-arm-required", action="store_true",
                   help="DANGEROUS: brew without a fresh arm. Needs --i-have-a-cup-sensor")
    r.add_argument("--i-have-a-cup-sensor", action="store_true", help=argparse.SUPPRESS)
    sub.add_parser("arm")
    sub.add_parser("disarm")
    sub.add_parser("status")
    a = ap.parse_args(argv)
    if a.cmd == "run":
        a.at = a.at or env("SCHEDULE", "").split()
        if not a.at:
            ap.error("give at least one --at entry (or SCHEDULE env)")
        if a.no_arm_required and not a.i_have_a_cup_sensor:
            ap.error("--no-arm-required brews into whatever is under the spout; refusing without "
                     "--i-have-a-cup-sensor")
    return a


def http_app(sched: Scheduler, token: str | None):
    from fastapi import FastAPI, Header, HTTPException

    app = FastAPI(title="Nespresso scheduler")

    def check(auth: str | None):
        if token and not (auth and hmac.compare_digest(auth.removeprefix("Bearer ").strip(), token)):
            raise HTTPException(401, "bearer token required")

    @app.get("/status")
    async def status():
        return sched.status()

    @app.post("/arm")
    async def arm(authorization: str | None = Header(None)):
        check(authorization)
        sched.arm()
        return sched.status()

    @app.post("/disarm")
    async def disarm(authorization: str | None = Header(None)):
        check(authorization)
        sched.disarm()
        return sched.status()

    return app


async def amain(a, sched: Scheduler) -> None:
    tasks = [asyncio.create_task(sched.run())]
    if a.http_port:
        import uvicorn

        server = uvicorn.Server(uvicorn.Config(http_app(sched, os.environ.get("SCHEDULER_TOKEN") or None),
                                               host="0.0.0.0", port=a.http_port, log_level="warning"))
        tasks.append(asyncio.create_task(server.serve()))
    await asyncio.gather(*tasks)


def main(argv=None) -> None:
    a = parse_args(argv)
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if a.cmd == "run":
        from ..notifier.__main__ import build_backends

        entries = [Entry.parse(s) for s in a.at]
        sched = Scheduler(HubClient(a.hub), entries, Path(a.state), build_backends(a.notify or ["console"]),
                          a.arm_ttl, require_arm=not a.no_arm_required, dry_run=a.dry_run)
        logging.getLogger("extensions.scheduler").info("schedule: %s (dry_run=%s)",
                                                       ", ".join(e.key for e in entries), a.dry_run)
        try:
            asyncio.run(amain(a, sched))
        except KeyboardInterrupt:
            pass
        return
    sched = Scheduler(None, [], Path(a.state), arm_ttl_h=a.arm_ttl)  # type: ignore[arg-type]
    if a.cmd == "arm":
        sched.arm()
    elif a.cmd == "disarm":
        sched.disarm()
    print(json.dumps(sched.status(), indent=2))


if __name__ == "__main__":
    main()
