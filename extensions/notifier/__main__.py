"""Push notifications for Nespresso Hub events.

    python -m extensions.notifier --hub http://localhost:8077 --backend console
    NTFY_TOPIC=my-secret-topic python -m extensions.notifier --backend ntfy --quiet-hours 22:00-07:00

Secrets are read from the environment (never commit them):
    NTFY_SERVER NTFY_TOPIC NTFY_TOKEN  TELEGRAM_BOT_TOKEN TELEGRAM_CHAT_ID
    PUSHOVER_TOKEN PUSHOVER_USER  NOTIFY_WEBHOOK_URL  APPRISE_URLS (space separated)
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os

from ..common.hubclient import HubClient
from . import backends as B
from .policy import DEFAULT_EVENTS, Policy, QuietHours
from .service import Notifier


def build_backends(names: list[str], env=os.environ) -> list[B.Backend]:
    out: list[B.Backend] = []
    for n in names:
        if n == "console":
            out.append(B.Console())
        elif n == "ntfy":
            out.append(B.Ntfy(env.get("NTFY_TOPIC", ""), env.get("NTFY_SERVER", "https://ntfy.sh"),
                              env.get("NTFY_TOKEN") or None, env.get("NTFY_CLICK") or None))
        elif n == "telegram":
            out.append(B.Telegram(env.get("TELEGRAM_BOT_TOKEN", ""), env.get("TELEGRAM_CHAT_ID", "")))
        elif n == "pushover":
            out.append(B.Pushover(env.get("PUSHOVER_TOKEN", ""), env.get("PUSHOVER_USER", "")))
        elif n == "webhook":
            out.append(B.Webhook(env["NOTIFY_WEBHOOK_URL"]))
        elif n == "apprise":
            out.append(B.AppriseBackend(env.get("APPRISE_URLS", "").split()))
        else:
            raise SystemExit(f"unknown backend {n!r}")
    return out


def parse_args(argv=None):
    env = os.environ.get
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hub", default=env("NESPRESSO_HUB_URL", "http://localhost:8077"))
    ap.add_argument("--backend", action="append",
                    default=None, help="console|ntfy|telegram|pushover|webhook|apprise (repeatable; "
                    "env NOTIFY_BACKENDS='ntfy telegram')")
    ap.add_argument("--events", default=env("NOTIFY_EVENTS", ",".join(DEFAULT_EVENTS)),
                    help="comma-separated event kinds to send")
    ap.add_argument("--quiet-hours", default=env("NOTIFY_QUIET_HOURS", ""), help="e.g. 22:00-07:00")
    ap.add_argument("--quiet-mode", choices=("defer", "drop"), default=env("NOTIFY_QUIET_MODE", "defer"))
    ap.add_argument("--cooldown", type=float, default=float(env("NOTIFY_COOLDOWN_S", "1800")),
                    help="seconds before the same alert may be sent again")
    ap.add_argument("--disconnect-grace", type=float, default=float(env("NOTIFY_DISCONNECT_GRACE_S", "180")))
    ap.add_argument("--dry-run", action="store_true", help="print to the console only, whatever --backend says")
    a = ap.parse_args(argv)
    a.backend = a.backend or env("NOTIFY_BACKENDS", "console").split()
    return a


def main(argv=None) -> None:
    a = parse_args(argv)
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    policy = Policy(events=tuple(e.strip() for e in a.events.split(",") if e.strip()),
                    cooldown_s=a.cooldown, quiet=QuietHours.parse(a.quiet_hours), quiet_mode=a.quiet_mode)
    notifier = Notifier(build_backends(["console"] if a.dry_run else a.backend), policy, a.disconnect_grace)
    try:
        asyncio.run(notifier.run(HubClient(a.hub)))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
