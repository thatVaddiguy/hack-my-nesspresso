"""Notification backends. Each one is `async send(event)`; secrets come from env/CLI only."""
from __future__ import annotations

import logging

import httpx

from ..common.events import HubEvent

log = logging.getLogger("extensions.notifier")

NTFY_PRIORITY = {"info": "default", "warning": "high", "critical": "urgent"}
NTFY_TAGS = {"brew_done": "coffee", "tank_empty": "droplet", "descale_needed": "wrench",
             "container_full": "wastebasket", "machine_error": "warning", "hub_disconnected": "electric_plug"}
PUSHOVER_PRIORITY = {"info": 0, "warning": 0, "critical": 1}


class Backend:
    name = "base"

    def __init__(self, http: httpx.AsyncClient | None = None):
        self.http = http or httpx.AsyncClient(timeout=10)

    async def send(self, ev: HubEvent) -> None:  # pragma: no cover - interface
        raise NotImplementedError


class Console(Backend):
    name = "console"

    def __init__(self, http=None, printer=print):
        super().__init__(http)
        self.printer = printer

    async def send(self, ev: HubEvent) -> None:
        self.printer(f"[{ev.severity.upper()}] {ev.title}" + (f" - {ev.message}" if ev.message else ""))


class Ntfy(Backend):
    """POST <server>/<topic>; optional access token (Authorization: Bearer tk_...)."""
    name = "ntfy"

    def __init__(self, topic: str, server: str = "https://ntfy.sh", token: str | None = None,
                 click: str | None = None, http=None):
        super().__init__(http)
        if not topic:
            raise ValueError("ntfy needs a topic (NTFY_TOPIC)")
        self.url = f"{server.rstrip('/')}/{topic}"
        self.token, self.click = token, click

    async def send(self, ev: HubEvent) -> None:
        # Non-ASCII in headers is unreliable; titles here are ASCII by construction.
        headers = {"Title": ev.title.encode("ascii", "replace").decode(),
                   "Priority": NTFY_PRIORITY.get(ev.severity, "default"),
                   "Tags": NTFY_TAGS.get(ev.kind, "coffee")}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if self.click:
            headers["Click"] = self.click
        r = await self.http.post(self.url, content=(ev.message or ev.title).encode(), headers=headers)
        r.raise_for_status()


class Telegram(Backend):
    name = "telegram"

    def __init__(self, bot_token: str, chat_id: str, http=None, api="https://api.telegram.org"):
        super().__init__(http)
        if not bot_token or not chat_id:
            raise ValueError("telegram needs TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID")
        self.url = f"{api}/bot{bot_token}/sendMessage"
        self.chat_id = chat_id

    async def send(self, ev: HubEvent) -> None:
        text = f"*{ev.title}*" + (f"\n{ev.message}" if ev.message else "")
        r = await self.http.post(self.url, json={"chat_id": self.chat_id, "text": text,
                                                 "parse_mode": "Markdown",
                                                 "disable_notification": ev.severity == "info"})
        r.raise_for_status()


class Pushover(Backend):
    name = "pushover"

    def __init__(self, app_token: str, user_key: str, http=None,
                 url="https://api.pushover.net/1/messages.json"):
        super().__init__(http)
        if not app_token or not user_key:
            raise ValueError("pushover needs PUSHOVER_TOKEN and PUSHOVER_USER")
        self.url, self.app_token, self.user_key = url, app_token, user_key

    async def send(self, ev: HubEvent) -> None:
        r = await self.http.post(self.url, data={"token": self.app_token, "user": self.user_key,
                                                 "title": ev.title, "message": ev.message or ev.title,
                                                 "priority": PUSHOVER_PRIORITY.get(ev.severity, 0)})
        r.raise_for_status()


class Webhook(Backend):
    """Generic JSON POST (Home Assistant webhook trigger, Node-RED http-in, n8n, ...)."""
    name = "webhook"

    def __init__(self, url: str, http=None):
        super().__init__(http)
        self.url = url

    async def send(self, ev: HubEvent) -> None:
        r = await self.http.post(self.url, json={"kind": ev.kind, "title": ev.title, "message": ev.message,
                                                 "severity": ev.severity, "ts": ev.ts, "data": ev.data})
        r.raise_for_status()


class AppriseBackend(Backend):
    """Any of Apprise's 100+ services via URLs, e.g. 'mailtos://user:pass@host', 'discord://...'.
    Optional dependency: `pip install apprise`."""
    name = "apprise"

    def __init__(self, urls: list[str], http=None):
        super().__init__(http)
        import apprise  # noqa: optional

        self.ap = apprise.Apprise()
        for u in urls:
            self.ap.add(u)

    async def send(self, ev: HubEvent) -> None:
        ok = await self.ap.async_notify(body=ev.message or ev.title, title=ev.title)
        if not ok:
            raise RuntimeError("apprise reported failure")
