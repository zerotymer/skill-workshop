"""BL-03 hook authoring (SPEC §10): versions, review, activation, dry runs."""

import json
import re
import socket

import pytest
from django.test import Client
from django.urls import reverse

from workshop.access.models import Role
from workshop.hooks import services as hooks
from workshop.hooks.models import HookAuditEvent, HookSubscription, HookVersion
from workshop.skills import services
from workshop.skills.models import AppendOnlyError, PackageArchive, PackageRevision, Review

pytestmark = pytest.mark.django_db

DESTINATION = "https://hooks.example.com"
URL = f"{DESTINATION}/workshop"
ENVELOPE = {
    "event_id",
    "event_type",
    "schema_version",
    "occurred_at",
    "workspace_id",
    "skill_id",
    "package_digest",
    "data",
}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Any outbound connection attempt fails the test."""
    attempts = []

    def refuse(*args, **kwargs):
        attempts.append(args)
        raise AssertionError(f"network access attempted: {args}")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    return attempts


@pytest.fixture(autouse=True)
def approved_destinations(settings):
    settings.HOOK_ALLOWED_DESTINATIONS = [DESTINATION]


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


@pytest.fixture
def skill(people, workspace):
    skill = services.create_skill(people["author"], workspace, "pdf-tools")
    services.replace_draft(
        people["author"], skill, {"SKILL.md": b"---\nname: pdf-tools\ndescription: P.\n---\n"}
    )
    revision = services.freeze(people["author"], skill)
    services.review(people["reviewer"], revision, Review.Decision.APPROVE)
    services.publish(people["maintainer"], skill, revision.digest, None)
    services.package_zip(revision)
    skill.refresh_from_db()
    return skill


def browser(user) -> Client:
    client = Client()
    client.force_login(user)
    return client


def url(view, workspace, pk=None):
    kwargs = {"slug": workspace.slug, **({"pk": pk} if pk else {})}
    return reverse(f"web:{view}", kwargs=kwargs)


def create(people, workspace, skill=None, **overrides):
    data = {
        "name": "notify",
        "skill": skill.name if skill else "",
        "event_type": "release.published",
        "url": URL,
        **overrides,
    }
    return browser(people["author"]).post(url("hook_create", workspace), data)


# Acceptance: dry run -----------------------------------------------------------------


def test_dry_run_returns_the_example_payload_without_network(people, workspace, skill, no_network):
    response = create(people, workspace, skill)
    assert response.status_code == 201
    subscription = HookSubscription.objects.get()

    page = browser(people["author"]).post(
        url("hook_dry_run", workspace, subscription.pk), {"version": "1"}
    )
    assert page.status_code == 200
    result = hooks.dry_run(
        people["author"], workspace, skill, "release.published", {"url": URL}, subscription
    )
    assert result["delivered"] is False and result["errors"] == []
    assert set(result["payload"]) == ENVELOPE
    assert result["payload"]["event_type"] == "release.published"
    assert result["payload"]["schema_version"] == "1"
    assert result["payload"]["package_digest"] == skill.published_revision.digest
    assert result["payload"]["skill_id"] == skill.pk
    assert re.fullmatch(r"t=\d+,v1=[0-9a-f]{64}", result["headers"]["Workshop-Signature"])
    assert "nothing was sent" in page.content.decode()
    assert no_network == []


@pytest.mark.parametrize(
    ("event_type", "target", "message"),
    [
        ("release.published", "https://evil.example/hook", "not approved"),
        ("release.published", "https://user:pw@hooks.example.com/x", "credentials"),
        ("release.published", "ftp://hooks.example.com/x", "absolute http(s) URL"),
        ("skill.deleted", URL, "unsupported event"),
    ],
)
def test_dry_run_reports_validation_errors(
    people, workspace, skill, event_type, target, message, no_network
):
    result = hooks.dry_run(people["author"], workspace, skill, event_type, {"url": target})
    assert any(message in e for e in result["errors"]), result["errors"]
    assert set(result["payload"]) == ENVELOPE  # the example payload is still shown
    assert no_network == []


def test_rolled_back_example_carries_the_previous_digest(people, workspace, skill):
    result = hooks.dry_run(people["author"], workspace, skill, "release.rolled_back", {"url": URL})
    assert result["payload"]["data"]["previous_digest"].startswith("sha256:")


# Acceptance: package digests are untouched ------------------------------------------


def snapshot():
    return (
        sorted(PackageRevision.objects.values_list("skill__name", "digest", "is_public")),
        sorted(PackageArchive.objects.values_list("revision__digest", "layout", "blob_id")),
    )


def test_changing_or_disabling_hooks_preserves_package_digests(people, workspace, skill):
    before = snapshot()
    create(people, workspace, skill)
    subscription = HookSubscription.objects.get()
    v2 = hooks.add_version(
        people["author"], subscription, "release.rolled_back", {"url": URL + "/v2"}
    )
    hooks.review(people["reviewer"], v2, "approve")
    hooks.activate(people["maintainer"], v2)
    hooks.disable(people["maintainer"], subscription)
    assert snapshot() == before


# Flow and permissions ----------------------------------------------------------------


def test_review_and_activation_flow_is_audited(people, workspace, skill):
    create(people, workspace, skill)
    subscription = HookSubscription.objects.get()
    v1 = subscription.versions.get(number=1)

    # Unapproved versions cannot be activated.
    response = browser(people["maintainer"]).post(
        url("hook_activate", workspace, subscription.pk), {"version": "1"}
    )
    assert response.status_code == 400

    # The author cannot approve their own version.
    response = browser(people["author"]).post(
        url("hook_review", workspace, subscription.pk), {"version": "1", "decision": "approve"}
    )
    assert response.status_code == 403

    hooks.review(people["reviewer"], v1, "approve")
    assert (
        browser(people["reviewer"])
        .post(url("hook_activate", workspace, subscription.pk), {"version": "1"})
        .status_code
        == 403
    )  # a Reviewer is not a Maintainer
    browser(people["maintainer"]).post(
        url("hook_activate", workspace, subscription.pk), {"version": "1"}
    )
    subscription.refresh_from_db()
    assert subscription.active_version_id == v1.pk

    browser(people["maintainer"]).post(url("hook_disable", workspace, subscription.pk))
    subscription.refresh_from_db()
    assert subscription.active_version is None

    actions = list(HookAuditEvent.objects.order_by("id").values_list("action", "actor__username"))
    assert actions == [
        ("create", "author"),
        ("review", "reviewer"),
        ("activate", "maintainer"),
        ("disable", "maintainer"),
    ]


def test_versions_are_immutable(people, workspace, skill):
    create(people, workspace, skill)
    version = HookVersion.objects.get()
    version.config = {"url": "https://elsewhere.example"}
    with pytest.raises(AppendOnlyError):
        version.save()
    with pytest.raises(AppendOnlyError):
        version.delete()


def test_a_later_request_for_changes_withdraws_approval(people, workspace, skill):
    create(people, workspace, skill)
    v1 = HookVersion.objects.get()
    hooks.review(people["reviewer"], v1, "approve")
    hooks.review(people["reviewer"], v1, "request_changes")
    with pytest.raises(hooks.HookInvalid):
        hooks.activate(people["maintainer"], v1)


def test_activation_rechecks_the_destination_allow_list(people, workspace, skill, settings):
    create(people, workspace, skill)
    v1 = HookVersion.objects.get()
    hooks.review(people["reviewer"], v1, "approve")
    settings.HOOK_ALLOWED_DESTINATIONS = []
    with pytest.raises(hooks.HookInvalid, match="not approved"):
        hooks.activate(people["maintainer"], v1)


def test_secret_is_shown_once(people, workspace, skill):
    response = create(people, workspace, skill)
    secret = HookSubscription.objects.get().secrets.get().value
    assert secret in response.content.decode()
    detail = browser(people["author"]).get(
        url("hook_detail", workspace, HookSubscription.objects.get().pk)
    )
    assert secret not in detail.content.decode()
    assert secret not in json.dumps(
        hooks.dry_run(people["author"], workspace, skill, "release.published", {"url": URL})
    )


def test_readers_and_outsiders_see_no_hooks(people, workspace, skill, make_user):
    create(people, workspace, skill)
    pk = HookSubscription.objects.get().pk
    reader = browser(people["reader"])
    assert ">notify<" not in reader.get(url("hooks_list", workspace)).content.decode()
    assert reader.get(url("hook_detail", workspace, pk)).status_code == 404
    outsider = browser(make_user("outsider"))
    assert outsider.get(url("hooks_list", workspace)).status_code == 404
    assert outsider.get(url("hook_detail", workspace, pk)).status_code == 404


def test_skill_scoped_author_stays_in_their_skill(people, workspace, skill, make_user, grant):
    scoped = make_user("scoped")
    grant(scoped, Role.AUTHOR, workspace, skill=skill)
    client = browser(scoped)
    workspace_hook = client.post(
        url("hook_create", workspace),
        {"name": "all", "skill": "", "event_type": "release.published", "url": URL},
    )
    assert workspace_hook.status_code == 403
    own = client.post(
        url("hook_create", workspace),
        {"name": "mine", "skill": skill.name, "event_type": "release.published", "url": URL},
    )
    assert own.status_code == 201

    create(people, workspace)  # a workspace-wide hook by a workspace Author
    wide = HookSubscription.objects.get(skill__isnull=True)
    assert client.get(url("hook_detail", workspace, wide.pk)).status_code == 404
    listing = client.get(url("hooks_list", workspace)).content.decode()
    assert "mine" in listing and ">notify<" not in listing


def test_author_who_is_also_reviewer_cannot_approve_own_version(
    people, workspace, skill, make_user, grant
):
    from workshop.access.policy import Forbidden

    both = make_user("both")
    grant(both, Role.AUTHOR, workspace)
    grant(both, Role.REVIEWER, workspace)
    subscription, _ = hooks.create_subscription(
        both, workspace, "mine", skill, "release.published", {"url": URL}
    )
    v1 = subscription.versions.get()
    with pytest.raises(Forbidden):
        hooks.review(both, v1, "approve")
    response = browser(both).post(
        url("hook_review", workspace, subscription.pk), {"version": "1", "decision": "approve"}
    )
    assert response.status_code == 403
    assert not v1.reviews.exists()
    # Another reviewer's approval counts; a self-approval would not even if recorded.
    hooks.review(people["reviewer"], v1, "approve")
    assert hooks.is_approved(v1)
