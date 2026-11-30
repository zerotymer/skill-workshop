"""Forwarded headers are honoured only from the designated proxies (SPEC §10 BL-01)."""

import anyio
import pytest
from django.conf import settings

from workshop.config.asgi import trust_proxies


async def _echo(scope, receive, send):
    body = f"{scope['scheme']} {scope['client'][0]}".encode()
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": body})


def run(app, peer: str, headers: dict[str, str]) -> str:
    scope = {
        "type": "http",
        "scheme": "http",
        "path": "/",
        "client": (peer, 40000),
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
    }
    sent: list[bytes] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        if message["type"] == "http.response.body":
            sent.append(message["body"])

    async def call():
        await app(scope, receive, send)

    anyio.run(call)
    return b"".join(sent).decode()


FORWARDED = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.7"}


@pytest.mark.parametrize(
    ("trusted", "peer", "expected"),
    [
        (["127.0.0.1"], "127.0.0.1", "https 203.0.113.7"),  # the designated proxy
        (["10.0.0.0/8"], "10.1.2.3", "https 203.0.113.7"),  # CIDRs work too
        (["127.0.0.1"], "198.51.100.9", "http 198.51.100.9"),  # anyone else is ignored
        ([], "127.0.0.1", "http 127.0.0.1"),  # trust nobody by default
    ],
)
def test_only_trusted_peers_may_forward(trusted, peer, expected):
    assert run(trust_proxies(_echo, trusted), peer, FORWARDED) == expected


def test_forwarded_host_is_never_used():
    app = trust_proxies(_echo, ["127.0.0.1"])
    assert run(app, "127.0.0.1", {"X-Forwarded-Host": "evil.example"}) == "http 127.0.0.1"


def test_external_origin_is_allowed_and_trusted_for_csrf():
    host = settings.WORKSHOP_ORIGIN.split("://", 1)[1].split(":")[0]
    assert host in settings.ALLOWED_HOSTS
    assert settings.WORKSHOP_ORIGIN in settings.CSRF_TRUSTED_ORIGINS


def test_healthz_reports_the_direct_scheme_without_a_proxy(client):
    assert client.get("/healthz").json() == {"status": "ok", "scheme": "http"}
