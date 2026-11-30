"""M6 integration tests: remote MCP over Streamable HTTP (SPEC §7, §8, acceptance criterion 12).

Everything runs through the real ASGI composition (`workshop.config.asgi.build`) with
the official SDK client over `httpx2.ASGITransport`. Database setup happens in sync
fixtures; the async tests touch the ORM only through `sync_to_async`.
"""

import base64
import contextlib
import hashlib
import json
import secrets
import time
from urllib.parse import parse_qs, urlsplit

import httpx2
import jwt
import pytest
from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import connections
from django.test import Client
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from oauth2_provider.models import get_application_model

from workshop.access import services as access
from workshop.access.models import Role, RoleGrant
from workshop.config.asgi import build
from workshop.mcp.server import create_app, create_server
from workshop.oauth.keys import get_signing_key
from workshop.skills import services
from workshop.skills.models import Review

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.anyio]

ORIGIN = settings.WORKSHOP_ORIGIN
REDIRECT = "http://127.0.0.1/callback"
NAME = "pdf-tools"
FILES = {
    "SKILL.md": (
        b"---\nname: pdf-tools\ndescription: Read and convert PDF files.\n---\n"
        b"Use [the guide](references/guide.md).\n"
    ),
    "references/guide.md": b"# Guide\r\nStep one.\n",
    "references/api/index.md": b"# API\n",
    "assets/logo.png": b"\x89PNG\r\n\x1a\n\x00\x01",
}


@pytest.fixture
def anyio_backend():
    return "asyncio"


# Sync fixtures: data and tokens -------------------------------------------------


@pytest.fixture
def people(make_user, workspace, grant):
    users = {}
    for name, role in [
        ("author", Role.AUTHOR),
        ("reviewer", Role.REVIEWER),
        ("maintainer", Role.MAINTAINER),
        ("reader", Role.READER),
    ]:
        users[name] = make_user(name)
        grant(users[name], role, workspace)
    users["outsider"] = make_user("outsider")
    return users


@pytest.fixture
def world(people, workspace):
    """pdf-tools: published (private) plus a newer candidate; secret-notes: never published."""
    author, reviewer, maintainer = (people[k] for k in ("author", "reviewer", "maintainer"))
    skill = services.create_skill(author, workspace, NAME)
    services.replace_draft(author, skill, FILES)
    published = services.freeze(author, skill)
    services.review(reviewer, published, Review.Decision.APPROVE)
    services.publish(maintainer, skill, published.digest, None)
    services.replace_draft(author, skill, {**FILES, "references/guide.md": b"# Draft guide\n"})
    candidate = services.freeze(author, skill)

    secret = services.create_skill(author, workspace, "secret-notes")
    services.replace_draft(
        author, secret, {"SKILL.md": b"---\nname: secret-notes\ndescription: Hidden.\n---\n"}
    )
    services.freeze(author, secret)
    return {"skill": skill, "published": published.digest, "candidate": candidate.digest}


@pytest.fixture
def app_client(owner):
    return get_application_model().objects.create(
        name="agent",
        client_type="public",
        authorization_grant_type="authorization-code",
        redirect_uris=REDIRECT,
        skip_authorization=True,
        user=owner,
    )


def pkce():
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def oauth_token(user, app, *, resource, scope="skills:read") -> str:
    browser = Client()
    browser.force_login(user)
    verifier, challenge = pkce()
    response = browser.get(
        "/o/authorize/",
        {
            "response_type": "code",
            "client_id": app.client_id,
            "redirect_uri": REDIRECT,
            "scope": scope,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": resource,
        },
    )
    code = parse_qs(urlsplit(response["Location"]).query)["code"][0]
    token = Client().post(
        "/o/token/",
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "client_id": app.client_id,
            "code_verifier": verifier,
        },
    )
    assert token.status_code == 200, token.content
    return token.json()["access_token"]


@pytest.fixture
def tokens(people, app_client, world):
    return {
        name: oauth_token(user, app_client, resource=settings.MCP_RESOURCE)
        for name, user in people.items()
    }


@pytest.fixture
def session_cookie(people):
    browser = Client()
    browser.force_login(people["reader"])
    return browser.cookies[settings.SESSION_COOKIE_NAME].value


# Async helpers ------------------------------------------------------------------


@contextlib.asynccontextmanager
async def asgi_app():
    """A fresh composed app per test: the SDK's session manager runs only once."""
    server = create_server()
    app = build(create_app(server))
    try:
        async with server.session_manager.run():
            yield app
    finally:
        # sync_to_async work ran in a worker thread; release its connection for teardown.
        await sync_to_async(connections.close_all)()


def http(app, **kwargs) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=ORIGIN, **kwargs)


@contextlib.asynccontextmanager
async def mcp(app, token):
    async with http(app, headers={"Authorization": f"Bearer {token}"}) as client:
        async with streamable_http_client(f"{ORIGIN}/mcp", http_client=client) as streams:
            async with ClientSession(*streams[:2]) as session:
                await session.initialize()
                yield session


async def call(session, tool, **arguments) -> dict:
    result = await session.call_tool(tool, arguments)
    if result.is_error:
        return {"error": " ".join(getattr(c, "text", "") for c in result.content)}
    return result.structured_content


INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "probe", "version": "0"},
    },
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


# Acceptance criterion 12 --------------------------------------------------------


async def test_ac12_discovery_pkce_and_read_from_only_the_mcp_url(
    world, app_client, session_cookie
):
    async with asgi_app() as app, http(app) as client:
        # 1. A protected MCP request without a token points at the resource metadata.
        response = await client.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)
        assert response.status_code == 401
        challenge = response.headers["www-authenticate"]
        assert 'scope="skills:read"' in challenge
        metadata_url = challenge.split('resource_metadata="')[1].split('"')[0]
        assert metadata_url == f"{ORIGIN}/.well-known/oauth-protected-resource/mcp"

        # 2. Resource metadata names the issuer; 3. issuer metadata names the endpoints.
        resource = (await client.get(urlsplit(metadata_url).path)).json()
        assert resource["resource"] == settings.MCP_RESOURCE
        issuer = resource["authorization_servers"][0]
        server = await client.get(f"{urlsplit(issuer).path}/.well-known/oauth-authorization-server")
        server = server.json()
        assert server["issuer"] == issuer
        assert "S256" in server["code_challenge_methods_supported"]

        # 4. Authorize in the browser (signed-in session) with PKCE and the MCP resource.
        client.cookies.set(settings.SESSION_COOKIE_NAME, session_cookie)
        verifier, challenge = pkce()
        authorize = await client.get(
            urlsplit(server["authorization_endpoint"]).path,
            params={
                "response_type": "code",
                "client_id": app_client.client_id,
                "redirect_uri": REDIRECT,
                "scope": "skills:read",
                "state": "st",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": resource["resource"],
            },
        )
        assert authorize.status_code == 302
        returned = parse_qs(urlsplit(authorize.headers["location"]).query)
        assert returned["state"] == ["st"] and returned["iss"] == [issuer]

        # 5. Exchange the code with the verifier and the same resource.
        exchange = await client.post(
            urlsplit(server["token_endpoint"]).path,
            data={
                "grant_type": "authorization_code",
                "code": returned["code"][0],
                "redirect_uri": REDIRECT,
                "client_id": app_client.client_id,
                "code_verifier": verifier,
                "resource": resource["resource"],
            },
        )
        assert exchange.status_code == 200, exchange.text
        token = exchange.json()["access_token"]

    async with asgi_app() as app, mcp(app, token) as session:
        found = await call(session, "search_skills", query="pdf")
        assert [s["name"] for s in found["skills"]] == [NAME]
        skill = await call(session, "get_skill", name=NAME)
        assert skill["digest"] == world["published"]
        reference = await call(
            session, "read_reference", name=NAME, digest=skill["digest"], path="references/guide.md"
        )
        assert reference["content"] == FILES["references/guide.md"].decode()


def test_ac12_wrong_verifier_or_changed_resource_fails_exchange(people, app_client):
    for resource_at_exchange, use_wrong_verifier in [
        (None, True),
        (settings.API_RESOURCE, False),
    ]:
        browser = Client()
        browser.force_login(people["reader"])
        verifier, challenge = pkce()
        response = browser.get(
            "/o/authorize/",
            {
                "response_type": "code",
                "client_id": app_client.client_id,
                "redirect_uri": REDIRECT,
                "scope": "skills:read",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": settings.MCP_RESOURCE,
            },
        )
        code = parse_qs(urlsplit(response["Location"]).query)["code"][0]
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "client_id": app_client.client_id,
            "code_verifier": pkce()[0] if use_wrong_verifier else verifier,
        }
        if resource_at_exchange:
            data["resource"] = resource_at_exchange
        exchange = Client().post("/o/token/", data)
        assert exchange.status_code == 400
        expected = "invalid_grant" if use_wrong_verifier else "invalid_target"
        assert exchange.json()["error"] == expected


@pytest.fixture
def rest_and_expired_tokens(people, app_client, world):
    rest = oauth_token(people["reader"], app_client, resource=settings.API_RESOURCE)
    valid = oauth_token(people["reader"], app_client, resource=settings.MCP_RESOURCE)
    claims = jwt.decode(valid, options={"verify_signature": False})
    claims.update(exp=int(time.time()) - 5, iat=int(time.time()) - 700)
    expired = jwt.encode(claims, get_signing_key(), algorithm="RS256")
    return {"rest": rest, "expired": expired, "valid": valid}


async def test_ac12_rest_only_and_expired_tokens_fail_at_mcp(rest_and_expired_tokens):
    async with asgi_app() as app, http(app) as client:
        for name in ("rest", "expired"):
            response = await client.post(
                "/mcp",
                json=INITIALIZE,
                headers={**MCP_HEADERS, "Authorization": f"Bearer {rest_and_expired_tokens[name]}"},
            )
            assert response.status_code == 401, name
            assert 'error="invalid_token"' in response.headers["www-authenticate"]
        ok = await client.post(
            "/mcp",
            json=INITIALIZE,
            headers={**MCP_HEADERS, "Authorization": f"Bearer {rest_and_expired_tokens['valid']}"},
        )
        assert ok.status_code == 200


@pytest.fixture
def write_only_token(people, app_client, world):
    return oauth_token(
        people["author"], app_client, resource=settings.MCP_RESOURCE, scope="drafts:write"
    )


async def test_token_without_read_scope_is_403(write_only_token):
    async with asgi_app() as app, http(app) as client:
        response = await client.post(
            "/mcp",
            json=INITIALIZE,
            headers={**MCP_HEADERS, "Authorization": f"Bearer {write_only_token}"},
        )
        assert response.status_code == 403
        assert 'error="insufficient_scope"' in response.headers["www-authenticate"]


# Visibility through MCP ---------------------------------------------------------


async def test_reader_sees_published_only(world, tokens):
    async with asgi_app() as app, mcp(app, tokens["reader"]) as session:
        found = await call(session, "search_skills")
        assert found == {
            "total": 1,
            "skills": [
                {
                    "name": NAME,
                    "description": "Read and convert PDF files.",
                    "digest": world["published"],
                    "public": False,
                }
            ],
        }
        candidate = await call(
            session, "read_reference", name=NAME, digest=world["candidate"], path="SKILL.md"
        )
        assert "error" in candidate
        hidden = await call(session, "get_skill", name="secret-notes")
        missing = await call(session, "get_skill", name="does-not-exist")
        assert "error" in hidden and "error" in missing
        skill = await call(session, "get_skill", name=NAME)
        assert [r["path"] for r in skill["references"]] == [
            "assets/logo.png",
            "references/api/index.md",
            "references/guide.md",
        ]
        binary = await call(
            session, "read_reference", name=NAME, digest=world["published"], path="assets/logo.png"
        )
        assert "not text" in binary["error"]


async def test_rollback_resolves_to_the_restored_revision(world, tokens, people):
    """Criterion 7 over MCP: the default revision follows the release pointer."""

    def publish_then_roll_back():
        skill = world["skill"]
        candidate = skill.revisions.get(digest=world["candidate"])
        services.review(people["reviewer"], candidate, Review.Decision.APPROVE)
        services.publish(people["maintainer"], skill, world["candidate"], world["published"])
        return skill

    async with asgi_app() as app, mcp(app, tokens["reader"]) as session:
        skill = await sync_to_async(publish_then_roll_back)()
        assert (await call(session, "get_skill", name=NAME))["digest"] == world["candidate"]
        await sync_to_async(services.rollback)(
            people["maintainer"], skill, world["published"], world["candidate"]
        )
        restored = await call(session, "get_skill", name=NAME)
        assert restored["digest"] == world["published"]
        found = await call(session, "search_skills")
        assert found["skills"][0]["digest"] == world["published"]


async def test_outsider_sees_nothing_until_public(world, tokens, people):
    async with asgi_app() as app, mcp(app, tokens["outsider"]) as session:
        assert (await call(session, "search_skills"))["total"] == 0
        assert "error" in await call(session, "get_skill", name=NAME)

        def make_public():
            revision = world["skill"].revisions.get(digest=world["published"])
            services.set_public(people["maintainer"], revision, True)

        await sync_to_async(make_public)()
        found = await call(session, "search_skills")
        assert [(s["name"], s["public"]) for s in found["skills"]] == [(NAME, True)]
        reference = await call(
            session,
            "read_reference",
            name=NAME,
            digest=world["published"],
            path="references/guide.md",
        )
        assert reference["content"].startswith("# Guide")

        # Withdrawal closes the same pinned reference on the next call (criterion 11).
        def withdraw():
            revision = world["skill"].revisions.get(digest=world["published"])
            services.set_public(people["maintainer"], revision, False)

        await sync_to_async(withdraw)()
        assert (await call(session, "search_skills"))["total"] == 0
        pinned = await call(
            session,
            "read_reference",
            name=NAME,
            digest=world["published"],
            path="references/guide.md",
        )
        assert "error" in pinned and "content" not in pinned


async def test_revocation_applies_to_the_next_call(world, tokens, owner, workspace, people):
    async with asgi_app() as app, mcp(app, tokens["reader"]) as session:
        assert (await call(session, "search_skills"))["total"] == 1

        def revoke():
            grant = RoleGrant.objects.get(user=people["reader"], workspace=workspace)
            access.revoke_grant(owner, workspace, grant.pk)

        await sync_to_async(revoke)()
        assert (await call(session, "search_skills"))["total"] == 0
        assert "error" in await call(session, "get_skill", name=NAME)


async def test_search_filters_before_pagination(world, tokens, people, workspace):
    def more_skills():
        for index in range(3):
            name = f"tool-{index}"
            skill = services.create_skill(people["author"], workspace, name)
            services.replace_draft(
                people["author"],
                skill,
                {"SKILL.md": f"---\nname: {name}\ndescription: Tool {index}.\n---\n".encode()},
            )
            revision = services.freeze(people["author"], skill)
            services.review(people["reviewer"], revision, Review.Decision.APPROVE)
            services.publish(people["maintainer"], skill, revision.digest, None)

    await sync_to_async(more_skills)()
    async with asgi_app() as app, mcp(app, tokens["reader"]) as session:
        page = await call(session, "search_skills", limit=2, offset=1)
        assert page["total"] == 4  # secret-notes (never published) is not counted
        assert [s["name"] for s in page["skills"]] == ["tool-0", "tool-1"]
        assert json.dumps(page).count("secret") == 0


# Default public client ------------------------------------------------------------


@pytest.fixture
def newcomer_token(make_user, world):
    from tests.oauth.test_public_client import sign_in_and_consent

    redirect = "http://127.0.0.1:49152/callback"
    response, verifier = sign_in_and_consent(make_user("newcomer"), redirect_uri=redirect)
    code = parse_qs(urlsplit(response["Location"]).query)["code"][0]
    token = Client().post(
        "/o/token/",
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect,
            "client_id": settings.PUBLIC_CLIENT_ID,
            "code_verifier": verifier,
        },
    )
    assert token.status_code == 200, token.content
    return token.json()["access_token"]


async def test_any_account_reads_public_skills_through_the_default_client(
    newcomer_token, world, people
):
    async with asgi_app() as app, mcp(app, newcomer_token) as session:
        assert (await call(session, "search_skills"))["total"] == 0

        def make_public():
            revision = world["skill"].revisions.get(digest=world["published"])
            services.set_public(people["maintainer"], revision, True)

        await sync_to_async(make_public)()
        found = await call(session, "search_skills")
        assert [s["name"] for s in found["skills"]] == [NAME]
        assert "error" in await call(session, "get_skill", name="secret-notes")
