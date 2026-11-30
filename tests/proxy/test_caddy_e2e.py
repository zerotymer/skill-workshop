"""BL-01 end to end: Caddy terminates HTTPS in front of uvicorn (SPEC §10).

Starts the real ASGI app (`uvicorn --no-proxy-headers workshop.config.asgi:application`)
against the test database and a Caddy with `tls internal` on free ports, then works only
through the external HTTPS URL. Skipped when `caddy` is not installed. Caddy's data and
config live in a temporary directory; the system Caddy configuration is never touched.
"""

import base64
import hashlib
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import anyio
import httpx2
import jwt
import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from workshop.access.models import Role
from workshop.skills import services
from workshop.skills.models import Review

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.proxy]

ROOT = Path(__file__).resolve().parents[2]
NAME = "pdf-tools"
FILES = {
    "SKILL.md": (
        b"---\nname: pdf-tools\ndescription: PDFs.\n---\nSee [guide](references/guide.md).\n"
    ),
    "references/guide.md": b"# Guide through the proxy\n",
}
PASSWORD = "correct horse battery staple"
REDIRECT = "http://127.0.0.1:53999/callback"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for(url: str, *, verify, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            httpx2.get(url, verify=verify, timeout=2)
            return
        except httpx2.HTTPError:
            time.sleep(0.2)
    raise RuntimeError(f"{url} did not come up")


@pytest.fixture
def released(make_user, workspace, grant):
    users = get_user_model().objects
    reader = users.create_user("proxy-reader", password=PASSWORD)
    author, reviewer, maintainer = make_user("a"), make_user("r"), make_user("m")
    grant(reader, Role.READER, workspace)
    grant(author, Role.AUTHOR, workspace)
    grant(reviewer, Role.REVIEWER, workspace)
    grant(maintainer, Role.MAINTAINER, workspace)
    skill = services.create_skill(author, workspace, NAME)
    services.replace_draft(author, skill, FILES)
    revision = services.freeze(author, skill)
    services.review(reviewer, revision, Review.Decision.APPROVE)
    services.publish(maintainer, skill, revision.digest, None)
    return revision.digest


@pytest.fixture
def stack(released, tmp_path):
    """uvicorn (app) + Caddy (TLS) on free ports. Yields (external origin, TLS context)."""
    caddy = shutil.which("caddy")
    if caddy is None:
        pytest.skip("caddy is not installed")
    app_port, https_port, http_port = free_port(), free_port(), free_port()
    origin = f"https://localhost:{https_port}"

    db = connection.settings_dict
    env = {
        **os.environ,
        "DJANGO_DEBUG": "true",
        "POSTGRES_DB": db["NAME"],  # the pytest database with the data above
        "POSTGRES_HOST": db["HOST"] or "localhost",
        "POSTGRES_PORT": str(db["PORT"] or 5432),
        "WORKSHOP_ORIGIN": origin,
        "TRUSTED_PROXIES": "127.0.0.1",
        "JWT_SIGNING_KEY": settings.JWT_SIGNING_KEY,
    }
    app = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "--no-proxy-headers",
            "--host",
            "127.0.0.1",
            "--port",
            str(app_port),
            "--log-level",
            "warning",
            "workshop.config.asgi:application",
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    caddyfile = tmp_path / "Caddyfile"
    caddyfile.write_text(
        "{\n\tadmin off\n\tskip_install_trust\n"
        f"\thttp_port {http_port}\n\thttps_port {https_port}\n"
        "\tauto_https disable_redirects\n}\n"
        f"https://localhost:{https_port} {{\n\ttls internal\n"
        f"\treverse_proxy 127.0.0.1:{app_port} {{\n\t\tflush_interval -1\n\t}}\n}}\n"
    )
    proxy = subprocess.Popen(
        [caddy, "run", "--config", str(caddyfile), "--adapter", "caddyfile"],
        env={
            **os.environ,
            "XDG_DATA_HOME": str(tmp_path / "data"),
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        wait_for(f"http://127.0.0.1:{app_port}/connect", verify=False)
        ca = tmp_path / "data" / "caddy" / "pki" / "authorities" / "local" / "root.crt"
        deadline = time.monotonic() + 30
        while not ca.exists() and time.monotonic() < deadline:
            time.sleep(0.2)
        context = ssl.create_default_context(cafile=str(ca))
        wait_for(f"{origin}/connect", verify=context)
        yield origin, context
    finally:
        for process in (proxy, app):
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()


def _hidden(html: str, name: str) -> str:
    match = re.search(rf'name="{name}" value="([^"]*)"', html) or re.search(
        rf'value="([^"]*)" name="{name}"', html
    )
    assert match, f"no {name} in form"
    return match.group(1)


def test_bl01_everything_through_caddy(stack, released):
    origin, ca = stack
    browser = httpx2.Client(base_url=origin, verify=ca, follow_redirects=False)

    # Caddy is the trusted proxy, so the app sees the external https scheme.
    assert browser.get("/healthz").json() == {"status": "ok", "scheme": "https"}

    # Discovery from the external URL names the external issuer and audiences.
    mcp_meta = browser.get("/.well-known/oauth-protected-resource/mcp").json()
    assert mcp_meta["resource"] == f"{origin}/mcp"
    assert mcp_meta["authorization_servers"] == [origin]
    server = browser.get("/.well-known/oauth-authorization-server").json()
    assert server["issuer"] == origin
    assert server["token_endpoint"] == f"{origin}/o/token/"

    # Private downloads still need authorization behind the proxy.
    package = f"/skills/{NAME}/versions/{released}/package.zip"
    anonymous = browser.get(package)
    assert anonymous.status_code == 302 and "/accounts/login/" in anonymous.headers["location"]
    rest = browser.get(f"/api/skills/{NAME}/versions/{released}/manifest")
    assert rest.status_code == 401
    assert f"{origin}/.well-known/oauth-protected-resource/api" in rest.headers["www-authenticate"]

    # Log in through the proxy: CSRF must accept the forwarded https scheme.
    page = browser.get("/accounts/login/")
    assert page.status_code == 200
    login = browser.post(
        "/accounts/login/",
        data={
            "username": "proxy-reader",
            "password": PASSWORD,
            "csrfmiddlewaretoken": _hidden(page.text, "csrfmiddlewaretoken"),
        },
        headers={"Referer": f"{origin}/accounts/login/", "Origin": origin},
    )
    assert login.status_code == 302, login.text[:500]
    session_cookie = next(c for c in browser.cookies.jar if c.name == settings.SESSION_COOKIE_NAME)
    assert session_cookie.secure  # external origin is https

    download = browser.get(package)
    assert download.status_code == 200
    assert download.headers["content-type"] == "application/zip"

    # PKCE with the default public client, consent screen included.
    verifier = "v" * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    params = {
        "response_type": "code",
        "client_id": settings.PUBLIC_CLIENT_ID,
        "redirect_uri": REDIRECT,
        "scope": "skills:read",
        "state": "st",
        "code_challenge": challenge.rstrip(b"=").decode(),
        "code_challenge_method": "S256",
        "resource": f"{origin}/mcp",
    }
    consent = browser.get("/o/authorize/", params=params)
    assert consent.status_code == 200
    approved = browser.post(
        "/o/authorize/",
        data={
            **params,
            "allow": "Authorize",
            "csrfmiddlewaretoken": _hidden(consent.text, "csrfmiddlewaretoken"),
        },
        headers={"Referer": str(consent.url), "Origin": origin},
    )
    assert approved.status_code == 302, approved.text[:500]
    returned = parse_qs(urlsplit(approved.headers["location"]).query)
    assert returned["iss"] == [origin]
    token = browser.post(
        "/o/token/",
        data={
            "grant_type": "authorization_code",
            "code": returned["code"][0],
            "redirect_uri": REDIRECT,
            "client_id": settings.PUBLIC_CLIENT_ID,
            "code_verifier": verifier,
        },
    )
    assert token.status_code == 200, token.text
    access_token = token.json()["access_token"]
    claims = jwt.decode(access_token, options={"verify_signature": False})
    assert claims["iss"] == origin and claims["aud"] == f"{origin}/mcp"

    # The MCP response is an event stream that reaches the client through Caddy.
    with browser.stream(
        "POST",
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "proxy-test", "version": "0"},
            },
        },
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json, text/event-stream",
        },
    ) as stream:
        assert stream.status_code == 200
        assert stream.headers["content-type"].startswith("text/event-stream")
        assert "content-encoding" not in stream.headers
        first = next(stream.iter_lines())
        assert first.startswith(("event:", "data:", "id:", ":")) or first == ""

    async def read_over_mcp() -> str:
        headers = {"Authorization": f"Bearer {access_token}"}
        async with httpx2.AsyncClient(verify=ca, headers=headers) as client:
            async with streamable_http_client(f"{origin}/mcp", http_client=client) as streams:
                async with ClientSession(*streams[:2]) as session:
                    await session.initialize()
                    result = await session.call_tool(
                        "read_reference",
                        {"name": NAME, "digest": released, "path": "references/guide.md"},
                    )
                    return result.structured_content["content"]

    assert anyio.run(read_over_mcp) == FILES["references/guide.md"].decode()
    browser.close()
