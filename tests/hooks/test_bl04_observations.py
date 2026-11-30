"""BL-04 inbound: agent `skill.invoked` reports via `POST /api/events` (SPEC §10)."""

import io
import uuid

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client
from django.urls import reverse

from tests.oauth.test_m5 import cli_app, token_for  # noqa: F401  (cli_app is a fixture)
from workshop.access import services as access
from workshop.access.models import Role
from workshop.hooks.models import AgentObservation
from workshop.skills import services
from workshop.skills.models import Review

pytestmark = pytest.mark.django_db

NAME = "pdf-tools"
FILES = {"SKILL.md": b"---\nname: pdf-tools\ndescription: P.\n---\n"}
EVENTS = "/api/events"


@pytest.fixture(autouse=True)
def inbound(settings):  # noqa: F811 - the pytest-django fixture
    settings.HOOK_INBOUND_ENABLED = True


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


def release(people, skill, text: str):
    manifest = f"---\nname: {skill.name}\ndescription: P.\n---\n".encode()
    services.replace_draft(
        people["author"], skill, {"SKILL.md": manifest, "notes.md": text.encode()}
    )
    revision = services.freeze(people["author"], skill)
    services.review(people["reviewer"], revision, Review.Decision.APPROVE)
    current = skill.published_revision.digest if skill.published_revision_id else None
    services.publish(people["maintainer"], skill, revision.digest, current)
    skill.refresh_from_db()
    return revision


@pytest.fixture
def skill(people, workspace):
    skill = services.create_skill(people["author"], workspace, NAME)
    release(people, skill, "v1")
    return skill


def service_token(owner, workspace, username="reporter", skill=None, scope=None) -> str:
    out = io.StringIO()
    call_command(
        "create_service_identity",
        username,
        workspace=workspace.slug,
        role=Role.READER,
        granted_by=owner.username,
        **({"skill": skill} if skill else {}),
        stdout=out,
    )
    values = dict(line.split("=", 1) for line in out.getvalue().splitlines() if "=" in line)
    response = Client().post(
        "/o/token/",
        {
            "grant_type": "client_credentials",
            "client_id": values["client_id"],
            "client_secret": values["client_secret"],
            "scope": scope or "skills:read events:write",
            "resource": settings.API_RESOURCE,
        },
    )
    assert response.status_code == 200, response.content
    return response.json()["access_token"]


@pytest.fixture
def token(owner, workspace):
    return service_token(owner, workspace)


def post(token, body):
    client = Client(HTTP_AUTHORIZATION=f"Bearer {token}") if token else Client()
    return client.post(EVENTS, body, content_type="application/json")


def event(skill, digest=None, client="claude-code", observations=None, **overrides):
    body = {
        "event_id": str(uuid.uuid4()),
        "event_type": "skill.invoked",
        "schema_version": "1",
        "occurred_at": "2026-11-30T12:00:00+00:00",
        "workspace_id": skill.workspace_id,
        "skill_id": skill.pk,
        "package_digest": digest or skill.published_revision.digest,
        "data": {
            "client": client,
            "observations": {"outcome": "success", "duration_ms": 42, "subagent": False}
            if observations is None
            else observations,
        },
    }
    body.update(overrides)
    return body


# Acceptance: an invocation appears against the right revision ----------------------------


def test_invocation_is_recorded_against_the_revision(people, skill, token):
    first = skill.published_revision
    release(people, skill, "v2")
    response = post(token, event(skill, first.digest))
    assert response.status_code == 201, response.content
    assert response.json()["duplicate"] is False
    (row,) = AgentObservation.objects.all()
    assert (row.skill, row.revision, row.client) == (skill, first, "claude-code")
    assert row.source.username == "reporter"

    page = Client()
    page.force_login(people["author"])
    html = page.get(reverse("web:skill_detail", kwargs={"name": NAME})).content.decode()
    assert "Agent activity" in html and first.digest in html and ">42<" in html


def test_duplicate_report_is_one_logical_event(skill, token):
    body = event(skill)
    assert post(token, body).status_code == 201
    resent = {**body, "occurred_at": "2026-11-30T12:00:05+00:00"}  # a sender retry
    again = post(token, resent)
    assert again.status_code == 200 and again.json()["duplicate"] is True
    assert again.json()["occurred_at"] == "2026-11-30T12:00:00+00:00"
    assert AgentObservation.objects.count() == 1
    changed = {**body, "data": {**body["data"], "observations": {"outcome": "error"}}}
    assert post(token, changed).status_code == 409
    assert AgentObservation.objects.count() == 1


def test_same_event_id_from_another_source_is_its_own_event(owner, workspace, skill, token):
    other = service_token(owner, workspace, username="reporter-2")
    body = event(skill)
    assert post(token, body).status_code == 201
    assert post(other, body).status_code == 201
    assert AgentObservation.objects.count() == 2


def test_unsupported_observations_are_shown_as_unavailable(people, skill, token):
    assert post(token, event(skill, client="generic", observations={})).status_code == 201
    page = Client()
    page.force_login(people["maintainer"])
    html = page.get(reverse("web:skill_detail", kwargs={"name": NAME})).content.decode()
    activity = html.split("Agent activity", 1)[1]
    assert activity.count(">unavailable<") == 3
    # A client cannot claim an observation its adapter does not support.
    response = post(token, event(skill, client="generic", observations={"outcome": "success"}))
    assert response.status_code == 400
    assert "cannot report 'outcome'" in str(response.json()["errors"])


def test_activity_is_hidden_from_readers(people, skill, token):
    post(token, event(skill))
    page = Client()
    page.force_login(people["reader"])
    html = page.get(reverse("web:skill_detail", kwargs={"name": NAME})).content.decode()
    assert "Agent activity" not in html


# Content rules -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"prompt": "summarize my secrets"}, "unknown fields"),
        ({"data": {"client": "claude-code", "prompt": "hi"}}, "unknown data field"),
        (
            {"data": {"client": "claude-code", "observations": {"args": "report.pdf"}}},
            "unknown observation",
        ),
        (
            {"data": {"client": "claude-code", "observations": {"outcome": "maybe"}}},
            "outcome",
        ),
        ({"data": {"client": "unknown-agent"}}, "data.client"),
        ({"event_type": "release.published"}, "event_type"),
        ({"schema_version": "2"}, "schema_version"),
        ({"event_id": "not-a-uuid"}, "event_id"),
        ({"occurred_at": "2026-11-30T12:00:00"}, "occurred_at"),
    ],
)
def test_invalid_reports_are_rejected(skill, token, change, message):
    response = post(token, {**event(skill), **change})
    assert response.status_code == 400
    assert message in str(response.json()["errors"])
    assert not AgentObservation.objects.exists()


def test_target_must_match(people, workspace, owner, skill, token):
    other_ws = access.create_workspace(owner, "other", "Other")
    response = post(token, event(skill, workspace_id=other_ws.pk))
    assert response.status_code == 400 and "workspace_id" in str(response.json())
    # A digest that is not a revision of this skill.
    assert post(token, event(skill, digest="sha256:" + "a" * 64)).status_code == 404
    # A candidate the reporter (Reader) cannot see.
    services.replace_draft(people["author"], skill, {**FILES, "x.md": b"x"})
    candidate = services.freeze(people["author"], skill)
    assert post(token, event(skill, digest=candidate.digest)).status_code == 404
    assert not AgentObservation.objects.exists()


def test_identity_needs_a_role_on_the_skill(people, owner, workspace, skill):
    other = services.create_skill(people["author"], workspace, "other-skill")
    release(people, other, "x")
    scoped = service_token(owner, workspace, username="scoped", skill="other-skill")
    assert post(scoped, event(other)).status_code == 201
    assert post(scoped, event(skill)).status_code == 404
    # Public visibility alone does not allow reporting.
    services.set_public(people["maintainer"], skill.published_revision, True)
    assert post(scoped, event(skill)).status_code == 403


def test_humans_and_missing_scopes_are_refused(people, owner, workspace, skill, cli_app):  # noqa: F811
    human = token_for(people["author"], cli_app, scope="skills:read events:write")
    response = post(human["access_token"], event(skill))
    assert response.status_code == 403 and "service identities" in response.json()["detail"]

    read_only = service_token(owner, workspace, username="read-only", scope="skills:read")
    response = post(read_only, event(skill))
    assert response.status_code == 403
    assert 'error="insufficient_scope"' in response["WWW-Authenticate"]
    assert post(None, event(skill)).status_code == 401


def test_revoked_identity_is_refused(skill, token):
    assert post(token, event(skill)).status_code == 201
    out = io.StringIO()
    call_command("revoke_service_identity", "reporter", stdout=out)
    assert "revoked reporter" in out.getvalue()
    assert post(token, event(skill)).status_code == 401
    assert not get_user_model().objects.get(username="reporter").is_active


def test_inbound_disabled(skill, token, settings):
    settings.HOOK_INBOUND_ENABLED = False
    assert post(token, event(skill)).status_code == 404
    assert not AgentObservation.objects.exists()


def test_skill_detail_api_exposes_ids_for_adapters(skill, token):
    response = Client(HTTP_AUTHORIZATION=f"Bearer {token}").get(f"/api/skills/{NAME}")
    assert (response.json()["id"], response.json()["workspace_id"]) == (
        skill.pk,
        skill.workspace_id,
    )
