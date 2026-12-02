"""PIN/token auth for the hub: drop-in ASGI middleware (`install(app)`) or a reverse proxy."""
from .middleware import AuthConfig, LanAuthMiddleware, install

__all__ = ["AuthConfig", "LanAuthMiddleware", "install"]
