"""The default public client: any account can get a token from a native MCP or CLI client."""

import base64
import hashlib
import secrets
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from django.conf import settings
from django.test import Client
from oauth2_provider.models import get_application_model

from workshop.oauth.clients import ensure_public_client

pytestmark = pytest.mark.django_db


def pkce():
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def sign_in_and_consent(user, *, redirect_uri, scope="skills:read", resource=None):
    """Browser part: the consent screen, then approval. Returns (response, verifier)."""
    browser = Client()
    browser.force_login(user)
    verifier, challenge = pkce()
    params = {
        "response_type": "code",
        "client_id": settings.PUBLIC_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "scope": scope,
        "state": "s",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": resource or settings.MCP_RESOURCE,
    }
    page = browser.get("/o/authorize/", params)
    if page.status_code != 200:
        return page, verifier
    assert b"Authorize" in page.content  # DOT's consent screen; no silent approval
    approved = browser.post("/o/authorize/", {**params, "allow": "Authorize"})
    return approved, verifier


def test_default_client_exists_after_migrate():
    client = get_application_model().objects.get(client_id=settings.PUBLIC_CLIENT_ID)
    assert client.client_type == "public"
    assert client.authorization_grant_type == "authorization-code"
    assert client.redirect_uris.split() == settings.PUBLIC_CLIENT_REDIRECT_URIS
    assert client.skip_authorization is False


def test_ensure_is_idempotent_and_follows_settings(settings):
    before = get_application_model().objects.get(client_id=settings.PUBLIC_CLIENT_ID)
    settings.PUBLIC_CLIENT_REDIRECT_URIS = ["http://127.0.0.1/oauth/done"]
    after = ensure_public_client()
    assert after.pk == before.pk
    assert after.redirect_uris == "http://127.0.0.1/oauth/done"
    assert get_application_model().objects.filter(client_id=settings.PUBLIC_CLIENT_ID).count() == 1


@pytest.mark.parametrize(
    "redirect_uri", ["http://127.0.0.1:61234/callback", "http://localhost:7777/callback"]
)
def test_any_new_account_gets_a_token(make_user, redirect_uri):
    newcomer = make_user("newcomer")  # no grants at all
    response, verifier = sign_in_and_consent(newcomer, redirect_uri=redirect_uri)
    assert response.status_code == 302, response.content
    assert response["Location"].startswith(redirect_uri)
    code = parse_qs(urlsplit(response["Location"]).query)["code"][0]
    token = Client().post(
        "/o/token/",
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": settings.PUBLIC_CLIENT_ID,
            "code_verifier": verifier,
        },
    )
    assert token.status_code == 200, token.content
    body = token.json()
    claims = jwt.decode(body["access_token"], options={"verify_signature": False})
    assert claims["sub"] == str(newcomer.pk)
    assert claims["aud"] == settings.MCP_RESOURCE
    assert claims["scope"] == "skills:read"
    assert "refresh_token" in body


@pytest.mark.parametrize("scope", ["skills:read releases:publish", "drafts:write"])
def test_default_client_cannot_request_more_than_read(make_user, scope):
    response, _ = sign_in_and_consent(
        make_user("greedy"), redirect_uri="http://127.0.0.1:5000/callback", scope=scope
    )
    # DOT reports invalid_scope back to the registered redirect URI, without a code.
    assert response.status_code == 302
    query = parse_qs(urlsplit(response["Location"]).query)
    assert query.get("error") == ["invalid_scope"]
    assert "code" not in query


def test_non_loopback_redirect_is_refused(make_user):
    response, _ = sign_in_and_consent(
        make_user("victim"), redirect_uri="http://attacker.example/callback"
    )
    assert response.status_code != 302 or "attacker.example" not in response.get("Location", "")


def test_connect_page_is_public():
    page = Client().get("/connect")
    assert page.status_code == 200
    text = page.content.decode()
    assert settings.PUBLIC_CLIENT_ID in text and settings.MCP_RESOURCE in text
