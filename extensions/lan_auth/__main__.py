"""Run an authenticating reverse proxy in front of the hub.

    HOST=127.0.0.1 python -m nespresso_hub.server ...            # hub only on loopback
    NESPRESSO_HUB_PIN=4821 NESPRESSO_HUB_TOKEN=$(openssl rand -hex 24) \\
        python -m extensions.lan_auth --hub http://127.0.0.1:8077 --port 8078

Env: NESPRESSO_HUB_PIN  NESPRESSO_HUB_TOKEN(S)  NESPRESSO_HUB_AUTH_MODE=writes|all
     NESPRESSO_HUB_TRUSTED_NETWORKS="127.0.0.1/32"  NESPRESSO_HUB_QUERY_TOKEN=1  NESPRESSO_HUB_SECRET
"""
from __future__ import annotations

import argparse
import logging
import os

from .middleware import AuthConfig
from .proxy import create_proxy


def main(argv=None) -> None:
    env = os.environ.get
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hub", default=env("NESPRESSO_HUB_URL", "http://127.0.0.1:8077"))
    ap.add_argument("--host", default=env("AUTH_PROXY_HOST", "0.0.0.0"))
    ap.add_argument("--port", type=int, default=int(env("AUTH_PROXY_PORT", "8078")))
    ap.add_argument("--mode", choices=("writes", "all"), default=None)
    a = ap.parse_args(argv)
    logging.basicConfig(level=env("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = AuthConfig.from_env()
    if a.mode:
        cfg.mode = a.mode
    if not cfg.enabled:
        raise SystemExit("set NESPRESSO_HUB_PIN and/or NESPRESSO_HUB_TOKEN; refusing to run an open proxy")
    import uvicorn

    logging.getLogger("extensions.lan_auth").info("auth proxy on %s:%d -> %s (mode=%s)",
                                                  a.host, a.port, a.hub, cfg.mode)
    uvicorn.run(create_proxy(a.hub, cfg), host=a.host, port=a.port, log_level="warning",
                proxy_headers=False)


if __name__ == "__main__":
    main()
