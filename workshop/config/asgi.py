"""ASGI entry point: /mcp goes to the MCP SDK app, everything else to Django.

The lifespan scope goes to the MCP app only (Django does not handle lifespan); it
starts the SDK's session manager. Forwarded headers are applied once, here, and only
from `settings.TRUSTED_PROXIES` (SPEC §10 BL-01). Run the server with its own proxy
handling off, e.g. `uvicorn --no-proxy-headers workshop.config.asgi:application`.
"""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "workshop.config.settings")

django_application = get_asgi_application()  # sets up Django before the MCP imports

from django.conf import settings  # noqa: E402
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware  # noqa: E402

from workshop.mcp.server import create_app  # noqa: E402


def trust_proxies(app, trusted: list[str]):
    """Honour X-Forwarded-Proto/For only from the designated proxies; nobody if empty."""
    if not trusted:
        return app
    return ProxyHeadersMiddleware(app, trusted_hosts=trusted)


def build(mcp_app=None, trusted_proxies: list[str] | None = None):
    mcp_app = mcp_app or create_app()
    trusted = settings.TRUSTED_PROXIES if trusted_proxies is None else trusted_proxies

    async def application(scope, receive, send):
        if scope["type"] == "lifespan":
            await mcp_app(scope, receive, send)
            return
        path = scope.get("path", "")
        if path == "/mcp" or path.startswith("/mcp/"):
            await scope_with_challenge_scope(mcp_app, scope, receive, send)
            return
        await django_application(scope, receive, send)

    return trust_proxies(application, trusted)


async def scope_with_challenge_scope(app, scope, receive, send):
    """Add `scope="skills:read"` to the SDK's 401 challenge, as in SPEC §8 step 1."""

    async def send_with_scope(message):
        if message["type"] == "http.response.start" and message["status"] == 401:
            headers = []
            for name, value in message.get("headers", []):
                if name.lower() == b"www-authenticate" and b"scope=" not in value:
                    value = value + b', scope="skills:read"'
                headers.append((name, value))
            message = {**message, "headers": headers}
        await send(message)

    await app(scope, receive, send_with_scope)


application = build()
