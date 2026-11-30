"""M5 integration tests: SPEC §9 acceptance criteria 11, 13, 14 and the REST part of 12."""

import base64
import hashlib
import io
import secrets
import time
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from oauth2_provider.models import get_access_token_model, get_application_model

from workshop.access import services as access
from workshop.access.models import Role, RoleGrant
from workshop.accounts.models import ServiceIdentity
from workshop.oauth.keys import get_signing_key, public_jwk
from workshop.skills import services
from workshop.skills.models import Review, VisibilityEvent

pytestmark = pytest.mark.django_db

REDIRECT = "https://client.example/callback"
NAME = "pdf-tools"
FILES = {
    "SKILL.md": (
        b"---\nname: pdf-tools\ndescription: PDFs.\n---\nSee [guide](references/guide.md).\n"
    ),
    "references/guide.md": b"# Guide\r\n",
}


# Fixtures ---------------------------------------------------------------------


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
    return users


def release(people, skill, files) -> str:
    services.replace_draft(people["author"], skill, files)
    revision = services.freeze(people["author"], skill)
    services.review(people["reviewer"], revision, Review.Decision.APPROVE)
    current = skill.published_revision.digest if skill.published_revision_id else None
    services.publish(people["maintainer"], skill, revision.digest, current)
    return revision.digest


@pytest.fixture
def published(people, workspace):
    skill = services.create_skill(people["author"], workspace, NAME)
    digest = release(people, skill, FILES)
    skill.refresh_from_db()
    return skill, digest


@pytest.fixture
def cli_app(owner):
    return get_application_model().objects.create(
        name="workshop-cli",
        client_type="public",
        authorization_grant_type="authorization-code",
        redirect_uris=REDIRECT,
        skip_authorization=True,
        user=owner,
    )


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def authorize(user, app, *, scope="skills:read", resource=None) -> tuple[str, str]:
    """Run the browser part of the code flow and return (code, verifier)."""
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
            "state": "xyz",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": resource or settings.API_RESOURCE,
        },
    )
    assert response.status_code == 302, response.content
    query = parse_qs(urlsplit(response["Location"]).query)
    assert query["state"] == ["xyz"]
    assert query["iss"] == [settings.OAUTH_ISSUER]
    return query["code"][0], verifier


def exchange(app, code, verifier, **extra):
    return Client().post(
        "/o/token/",
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "client_id": app.client_id,
            "code_verifier": verifier,
            **extra,
        },
    )


def token_for(user, app, scope="skills:read", resource=None) -> dict:
    code, verifier = authorize(user, app, scope=scope, resource=resource)
    response = exchange(app, code, verifier)
    assert response.status_code == 200, response.content
    return response.json()


def api(token: str | None = None) -> Client:
    return Client(HTTP_AUTHORIZATION=f"Bearer {token}") if token else Client()


def skill_api(view, **kwargs):
    return reverse(f"api:{view}", kwargs={"name": NAME, **kwargs})


def web(view, **kwargs):
    return reverse(f"web:{view}", kwargs={"name": NAME, **kwargs})


# Discovery and acceptance criterion 12 (REST part) -----------------------------


def test_discovery_documents_are_public(published):
    resource = Client().get("/.well-known/oauth-protected-resource/api").json()
    assert resource["resource"] == settings.API_RESOURCE
    assert resource["authorization_servers"] == [settings.OAUTH_ISSUER]
    server = Client().get("/.well-known/oauth-authorization-server").json()
    assert server["issuer"] == settings.OAUTH_ISSUER
    assert server["code_challenge_methods_supported"] == ["S256"]
    assert set(server["scopes_supported"]) == set(settings.OAUTH_SCOPES)
    keys = Client().get("/o/jwks.json").json()["keys"]
    assert keys == [public_jwk(get_signing_key())]
    assert "d" not in keys[0]


def test_unauthenticated_request_gets_resource_metadata_challenge(published):
    response = api().get(skill_api("skill_detail"))
    assert response.status_code == 401
    challenge = response["WWW-Authenticate"]
    assert challenge.startswith("Bearer ")
    assert "/.well-known/oauth-protected-resource/api" in challenge


def test_ac12_pkce_flow_reads_a_reference(published, people, cli_app):
    _, digest = published
    tokens = token_for(people["reader"], cli_app)
    claims = jwt.decode(
        tokens["access_token"],
        get_signing_key().public_key(),
        algorithms=["RS256"],
        audience=settings.API_RESOURCE,
    )
    assert claims["iss"] == settings.OAUTH_ISSUER
    assert claims["aud"] == settings.API_RESOURCE
    assert claims["sub"] == str(people["reader"].pk)
    assert claims["exp"] - claims["iat"] == 600
    assert jwt.get_unverified_header(tokens["access_token"])["kid"]

    response = api(tokens["access_token"]).get(
        skill_api("file", digest=digest, path="references/guide.md")
    )
    assert response.status_code == 200
    assert response.content == FILES["references/guide.md"]


def test_ac12_wrong_verifier_fails_exchange(people, cli_app):
    code, _ = authorize(people["reader"], cli_app)
    response = exchange(cli_app, code, pkce()[0])
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_ac12_changed_resource_fails_exchange(people, cli_app):
    code, verifier = authorize(people["reader"], cli_app)
    response = exchange(cli_app, code, verifier, resource=settings.MCP_RESOURCE)
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_target"


def test_ac12_unknown_resource_is_rejected(people, cli_app):
    code, verifier = authorize(people["reader"], cli_app, resource="https://evil.example/api")
    response = exchange(cli_app, code, verifier)
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_target"


def test_ac12_mcp_token_fails_at_rest(published, people, cli_app):
    tokens = token_for(people["reader"], cli_app, resource=settings.MCP_RESOURCE)
    response = api(tokens["access_token"]).get(skill_api("skill_detail"))
    assert response.status_code == 401
    assert 'error="invalid_token"' in response["WWW-Authenticate"]


def test_expired_and_revoked_tokens_fail(published, people, cli_app):
    tokens = token_for(people["reader"], cli_app)
    token = tokens["access_token"]
    assert api(token).get(skill_api("skill_detail")).status_code == 200

    # A token with a past expiry, otherwise valid and signed with our key.
    claims = jwt.decode(token, options={"verify_signature": False})
    claims.update(exp=int(time.time()) - 5, iat=int(time.time()) - 700)
    expired = jwt.encode(claims, get_signing_key(), algorithm="RS256")
    assert api(expired).get(skill_api("skill_detail")).status_code == 401

    # Revocation removes the stored token, so its still-valid JWT stops working.
    get_access_token_model().objects.all().delete()
    assert api(token).get(skill_api("skill_detail")).status_code == 401


def test_tokens_in_query_string_are_ignored(published, people, cli_app):
    token = token_for(people["reader"], cli_app)["access_token"]
    response = api().get(skill_api("skill_detail"), {"access_token": token})
    assert response.status_code == 401


# Acceptance criterion 13 -------------------------------------------------------


def test_ac13_scope_limited_token_cannot_approve_or_publish(published, people, cli_app):
    skill, digest = published
    services.replace_draft(people["author"], skill, {**FILES, "references/guide.md": b"# v2\n"})
    candidate = services.freeze(people["author"], skill).digest

    reviewer_token = token_for(people["reviewer"], cli_app)["access_token"]
    response = api(reviewer_token).post(
        skill_api("reviews", digest=candidate),
        {"decision": "approve"},
        content_type="application/json",
    )
    assert response.status_code == 403
    assert 'error="insufficient_scope"' in response["WWW-Authenticate"]
    assert 'scope="reviews:approve"' in response["WWW-Authenticate"]

    maintainer_token = token_for(people["maintainer"], cli_app)["access_token"]
    response = api(maintainer_token).post(
        skill_api("publish"),
        {"digest": candidate, "expected_current": digest},
        content_type="application/json",
    )
    assert response.status_code == 403
    assert 'scope="releases:publish"' in response["WWW-Authenticate"]
    skill.refresh_from_db()
    assert skill.published_revision.digest == digest


def test_ac13_full_scopes_follow_roles(published, people, cli_app):
    skill, digest = published
    services.replace_draft(people["author"], skill, {**FILES, "references/guide.md": b"# v2\n"})
    candidate = services.freeze(people["author"], skill).digest

    reviewer = token_for(people["reviewer"], cli_app, scope="skills:read reviews:approve")
    response = api(reviewer["access_token"]).post(
        skill_api("reviews", digest=candidate),
        {"decision": "approve"},
        content_type="application/json",
    )
    assert response.status_code == 201

    # The scope is present, but the reader holds no Maintainer role.
    reader = token_for(people["reader"], cli_app, scope="skills:read releases:publish")
    response = api(reader["access_token"]).post(
        skill_api("publish"),
        {"digest": candidate, "expected_current": digest},
        content_type="application/json",
    )
    assert response.status_code == 404  # the reader cannot even see the candidate

    maintainer = token_for(people["maintainer"], cli_app, scope="skills:read releases:publish")
    stale = api(maintainer["access_token"]).post(
        skill_api("publish"),
        {"digest": candidate, "expected_current": ""},
        content_type="application/json",
    )
    assert stale.status_code == 409
    response = api(maintainer["access_token"]).post(
        skill_api("publish"),
        {"digest": candidate, "expected_current": digest},
        content_type="application/json",
    )
    assert response.status_code == 200
    skill.refresh_from_db()
    assert skill.published_revision.digest == candidate


def test_ac13_removing_last_role_denies_next_request(published, people, cli_app, owner, workspace):
    _, digest = published
    token = token_for(people["reader"], cli_app)["access_token"]
    url = skill_api("manifest", digest=digest)
    assert api(token).get(url).status_code == 200

    grant = RoleGrant.objects.get(user=people["reader"], workspace=workspace)
    access.revoke_grant(owner, workspace, grant.pk)
    assert api(token).get(url).status_code == 404  # same unexpired JWT


def test_ac13_browser_downloads_still_use_the_session(published, people):
    _, digest = published
    browser = Client()
    browser.force_login(people["reader"])
    response = browser.get(web("version_package", digest=digest))
    assert response.status_code == 200
    # REST never accepts the session.
    assert browser.get(skill_api("skill_detail")).status_code == 401


# Acceptance criterion 14 -------------------------------------------------------


def refresh(app, refresh_token):
    return Client().post(
        "/o/token/",
        {"grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": app.client_id},
    )


def test_ac14_refresh_rotates_and_detects_reuse(published, people, cli_app):
    first = token_for(people["reader"], cli_app)
    second = refresh(cli_app, first["refresh_token"])
    assert second.status_code == 200
    second = second.json()
    assert second["refresh_token"] != first["refresh_token"]
    claims = jwt.decode(second["access_token"], options={"verify_signature": False})
    assert claims["aud"] == settings.API_RESOURCE  # the resource survives refresh
    assert api(second["access_token"]).get(skill_api("skill_detail")).status_code == 200

    # Replaying the rotated-away token revokes the whole family.
    replay = refresh(cli_app, first["refresh_token"])
    assert replay.status_code == 400
    assert refresh(cli_app, second["refresh_token"]).status_code == 400
    assert api(second["access_token"]).get(skill_api("skill_detail")).status_code == 401


def make_service(owner, workspace, skill_name=NAME) -> tuple[str, str, object]:
    out = io.StringIO()
    call_command(
        "create_service_identity",
        "gitea-import",
        workspace=workspace.slug,
        skill=skill_name,
        granted_by=owner.username,
        stdout=out,
    )
    values = dict(line.split("=", 1) for line in out.getvalue().splitlines() if "=" in line)
    return (
        values["client_id"],
        values["client_secret"],
        get_user_model().objects.get(username="gitea-import"),
    )


def client_credentials(client_id, secret, scope, resource=None):
    return Client().post(
        "/o/token/",
        {
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": secret,
            "scope": scope,
            "resource": resource or settings.API_RESOURCE,
        },
    )


def test_ac14_ci_client_gets_tokens_without_a_user(published, owner, workspace, people):
    skill, digest = published
    other = services.create_skill(people["author"], workspace, "other-skill")
    client_id, secret, service_user = make_service(owner, workspace)
    assert ServiceIdentity.objects.filter(user=service_user).exists()

    response = client_credentials(client_id, secret, "skills:read drafts:write")
    assert response.status_code == 200, response.content
    body = response.json()
    assert "refresh_token" not in body
    token = body["access_token"]
    claims = jwt.decode(token, options={"verify_signature": False})
    assert claims["sub"] == str(service_user.pk)

    package = io.BytesIO()
    import zipfile

    with zipfile.ZipFile(package, "w") as archive:
        for path, content in {**FILES, "references/guide.md": b"# imported\n"}.items():
            archive.writestr(f"{NAME}/{path}", content)
    response = api(token).put(
        skill_api("draft"), package.getvalue(), content_type="application/zip"
    )
    assert response.status_code == 200, response.content
    frozen = api(token).post(skill_api("freeze"))
    assert frozen.status_code == 201

    # Its grant covers one skill only.
    response = api(token).put(
        reverse("api:draft", kwargs={"name": other.name}), b"x", content_type="application/zip"
    )
    assert response.status_code == 404

    # It cannot obtain publish or approval scopes, and lacks them on this token.
    for scope in ("releases:publish", "reviews:approve"):
        refused = client_credentials(client_id, secret, f"skills:read {scope}")
        assert refused.status_code == 400
        assert refused.json()["error"] == "invalid_scope"
    response = api(token).post(
        skill_api("publish"),
        {"digest": frozen.json()["digest"], "expected_current": digest},
        content_type="application/json",
    )
    assert response.status_code == 403


def test_service_identity_never_publishes_even_with_a_maintainer_grant(
    published, owner, workspace, people
):
    skill, digest = published
    _, _, service_user = make_service(owner, workspace)
    access.grant_role(owner, workspace, Role.MAINTAINER, user=service_user)
    access.grant_role(owner, workspace, Role.REVIEWER, user=service_user)
    services.replace_draft(people["author"], skill, {**FILES, "references/guide.md": b"# v3\n"})
    candidate = services.freeze(people["author"], skill)
    from workshop.access.policy import Forbidden

    with pytest.raises(Forbidden):
        services.review(service_user, candidate, Review.Decision.APPROVE)
    with pytest.raises(Forbidden):
        services.publish(service_user, skill, candidate.digest, digest)


# Acceptance criterion 11 -------------------------------------------------------


def test_ac11_public_release_and_withdrawal(published, people, cli_app):
    skill, digest = published
    anonymous = Client()
    pinned_web = [
        web("skill_detail"),
        web("version_manifest", digest=digest),
        web("version_package", digest=digest),
        web("version_file", digest=digest, path="references/guide.md"),
    ]
    pinned_api = [
        skill_api("skill_detail"),
        skill_api("manifest", digest=digest),
        skill_api("package", digest=digest),
        skill_api("file", digest=digest, path="references/guide.md"),
    ]

    # Publishing alone keeps the revision private.
    for url in pinned_web:
        response = anonymous.get(url)
        assert response.status_code == 302 and "/accounts/login/" in response["Location"], url
    for url in pinned_api:
        assert anonymous.get(url).status_code == 401, url
    assert api().get(reverse("api:skill_list")).json()["count"] == 0

    # Explicit public release by a Maintainer, through REST.
    maintainer = token_for(people["maintainer"], cli_app, scope="skills:read releases:publish")
    response = api(maintainer["access_token"]).put(
        skill_api("visibility", digest=digest), {"public": True}, content_type="application/json"
    )
    assert response.status_code == 200
    for url in pinned_web + pinned_api:
        assert anonymous.get(url).status_code == 200, url
    assert (
        anonymous.get(skill_api("file", digest=digest, path="references/guide.md")).content
        == (FILES["references/guide.md"])
    )
    listing = api().get(reverse("api:skill_list")).json()
    assert listing["count"] == 1 and listing["results"][0]["current_release"] == digest

    # Withdrawal closes anonymous access again, including pinned links.
    browser = Client()
    browser.force_login(people["maintainer"])
    response = browser.post(web("skill_visibility"), {"digest": digest, "public": "false"})
    assert response.status_code == 302
    for url in pinned_web:
        assert anonymous.get(url).status_code == 302, url
    for url in pinned_api:
        assert anonymous.get(url).status_code == 401, url

    events = list(VisibilityEvent.objects.order_by("id").values_list("public", "actor__username"))
    assert events == [(True, "maintainer"), (False, "maintainer")]


def test_new_revisions_start_private_and_history_hides_them(published, people, cli_app):
    skill, first = published
    services.set_public(people["maintainer"], skill.revisions.get(digest=first), True)
    second = release(people, skill, {**FILES, "references/guide.md": b"# v2\n"})

    detail = api().get(skill_api("skill_detail")).json()
    assert detail["current_release"] is None  # the current release is private
    assert [r["digest"] for r in detail["revisions"]] == [first]
    assert all(second not in (h["new_digest"], h["old_digest"]) for h in detail["history"])
    assert all(h["actor"] is None for h in detail["history"])
    assert api().get(skill_api("manifest", digest=second)).status_code == 401

    page = Client().get(web("skill_detail")).content.decode()
    assert first in page and second not in page


def test_only_published_revisions_can_be_made_public(published, people):
    skill, _ = published
    services.replace_draft(people["author"], skill, {**FILES, "references/guide.md": b"# x\n"})
    candidate = services.freeze(people["author"], skill)
    with pytest.raises(services.NotPublishable):
        services.set_public(people["maintainer"], candidate, True)


def test_reader_cannot_change_visibility(published, people):
    _, digest = published
    browser = Client()
    browser.force_login(people["reader"])
    response = browser.post(web("skill_visibility"), {"digest": digest, "public": "true"})
    assert response.status_code == 403


# Redirect URI schemes ------------------------------------------------------------


@pytest.mark.parametrize(
    ("registered", "requested"),
    [
        # HTTPS is the reverse proxy's job, so plain http redirect URIs are accepted.
        ("http://intranet.example/callback", "http://intranet.example/callback"),
        # Native apps listen on an ephemeral loopback port (RFC 8252 §7.3).
        ("http://127.0.0.1/callback", "http://127.0.0.1:53817/callback"),
    ],
)
def test_http_redirect_uris_are_allowed(published, people, owner, registered, requested):
    app = get_application_model().objects.create(
        name="native-cli",
        client_type="public",
        authorization_grant_type="authorization-code",
        redirect_uris=registered,
        skip_authorization=True,
        user=owner,
    )
    browser = Client()
    browser.force_login(people["reader"])
    verifier, challenge = pkce()
    response = browser.get(
        "/o/authorize/",
        {
            "response_type": "code",
            "client_id": app.client_id,
            "redirect_uri": requested,
            "scope": "skills:read",
            "state": "s",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": settings.API_RESOURCE,
        },
    )
    assert response.status_code == 302, response.content
    assert response["Location"].startswith(requested)
    code = parse_qs(urlsplit(response["Location"]).query)["code"][0]
    token = Client().post(
        "/o/token/",
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": requested,
            "client_id": app.client_id,
            "code_verifier": verifier,
        },
    )
    assert token.status_code == 200, token.content


def test_unregistered_redirect_uri_is_still_rejected(people, owner):
    app = get_application_model().objects.create(
        name="web-app",
        client_type="public",
        authorization_grant_type="authorization-code",
        redirect_uris="http://intranet.example/callback",
        skip_authorization=True,
        user=owner,
    )
    browser = Client()
    browser.force_login(people["reader"])
    _, challenge = pkce()
    response = browser.get(
        "/o/authorize/",
        {
            "response_type": "code",
            "client_id": app.client_id,
            "redirect_uri": "http://attacker.example/callback",
            "scope": "skills:read",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": settings.API_RESOURCE,
        },
    )
    # DOT shows an error page instead of redirecting to an unregistered URI.
    assert response.status_code != 302 or "attacker.example" not in response.get("Location", "")
