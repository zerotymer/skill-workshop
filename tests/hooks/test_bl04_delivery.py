"""BL-04 outbound: outbox, signed delivery, retries, replay, rotation (SPEC §10).

A local HTTP receiver stands in for the integration. It verifies signatures and
deduplicates by event ID, as the hook contract asks consumers to.
"""

import json
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from workshop.access.models import Role
from workshop.access.policy import Forbidden
from workshop.hooks import delivery as hook_delivery
from workshop.hooks import services as hooks
from workshop.hooks import signing
from workshop.hooks.models import HookAuditEvent, HookDelivery, HookSubscription
from workshop.jobs.models import Job
from workshop.jobs.worker import run_pending
from workshop.skills import services
from workshop.skills.models import Review

pytestmark = pytest.mark.django_db

FILES = {"SKILL.md": b"---\nname: pdf-tools\ndescription: P.\n---\n"}


class Receiver:
    """Records requests; answers with queued status codes (then 200)."""

    def __init__(self):
        self.requests: list[dict] = []
        self.responses: list[int] = []
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                receiver.requests.append(
                    {"path": self.path, "headers": dict(self.headers), "body": body}
                )
                status = receiver.responses.pop(0) if receiver.responses else 200
                self.send_response(status)
                if 300 <= status < 400:
                    self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def logical_events(self, secret: str) -> set[str]:
        """What a consumer would process: valid signatures, deduplicated by event ID."""
        seen = set()
        for request in self.requests:
            if signing.verify(request["headers"]["Workshop-Signature"], secret, request["body"]):
                seen.add(json.loads(request["body"])["event_id"])
        return seen


@pytest.fixture
def receiver(settings):
    instance = Receiver()
    instance.thread.start()
    settings.HOOK_ALLOWED_DESTINATIONS = [instance.origin]
    settings.HOOK_OUTBOUND_ENABLED = True
    settings.HOOK_DELIVERY_BACKOFF_SECONDS = 0
    yield instance
    instance.server.shutdown()
    instance.server.server_close()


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


def release(people, skill, text: str) -> str:
    services.replace_draft(people["author"], skill, {**FILES, "notes.md": text.encode()})
    revision = services.freeze(people["author"], skill)
    services.review(people["reviewer"], revision, Review.Decision.APPROVE)
    current = skill.published_revision.digest if skill.published_revision_id else None
    services.publish(people["maintainer"], skill, revision.digest, current)
    skill.refresh_from_db()
    return revision.digest


@pytest.fixture
def skill(people, workspace):
    return services.create_skill(people["author"], workspace, "pdf-tools")


def active_hook(people, workspace, url, skill=None, event="release.published"):
    subscription, secret = hooks.create_subscription(
        people["author"], workspace, f"hook-{event}", skill, event, {"url": url}
    )
    version = subscription.versions.get()
    hooks.review(people["reviewer"], version, "approve")
    hooks.activate(people["maintainer"], version)
    subscription.refresh_from_db()
    return subscription, secret


# Acceptance: one release reaches its subscribed handler ---------------------------------


def test_release_reaches_the_subscribed_handler_signed(people, workspace, skill, receiver):
    subscription, secret = active_hook(people, workspace, f"{receiver.origin}/in", skill)
    digest = release(people, skill, "v1")

    (row,) = HookDelivery.objects.all()
    assert row.status == "pending" and receiver.requests == []  # nothing before the worker
    run_pending()

    (request,) = receiver.requests
    assert request["path"] == "/in"
    assert signing.verify(request["headers"]["Workshop-Signature"], secret, request["body"])
    assert not signing.verify(request["headers"]["Workshop-Signature"], "wrong", request["body"])
    payload = json.loads(request["body"])
    assert payload["event_type"] == "release.published"
    assert payload["package_digest"] == digest
    assert (payload["workspace_id"], payload["skill_id"]) == (workspace.pk, skill.pk)
    assert payload["data"] == {"skill": "pdf-tools", "action": "publish", "previous_digest": None}
    assert request["headers"]["Workshop-Event-Id"] == payload["event_id"]
    assert request["headers"]["Workshop-Event"] == "release.published"
    row.refresh_from_db()
    assert (row.status, row.attempts, row.last_status_code) == ("delivered", 1, 200)
    assert str(row.event_id) == payload["event_id"]
    assert receiver.logical_events(secret) == {payload["event_id"]}


def test_matching_by_event_and_scope(people, workspace, skill, receiver):
    other = services.create_skill(people["author"], workspace, "other-skill")
    published_hook, _ = active_hook(people, workspace, f"{receiver.origin}/ws")  # workspace
    rolled, _ = active_hook(people, workspace, f"{receiver.origin}/rb", event="release.rolled_back")
    elsewhere, _ = active_hook(people, workspace, f"{receiver.origin}/other", other)

    first = release(people, skill, "v1")
    release(people, skill, "v2")
    services.rollback(people["maintainer"], skill, first, skill.published_revision.digest)
    run_pending()

    paths = sorted(r["path"] for r in receiver.requests)
    assert paths == ["/rb", "/ws", "/ws"]
    rollback = json.loads(next(r for r in receiver.requests if r["path"] == "/rb")["body"])
    assert rollback["event_type"] == "release.rolled_back"
    assert rollback["package_digest"] == first
    assert rollback["data"]["previous_digest"] != first
    assert not elsewhere.deliveries.exists()


def test_one_event_id_shared_by_all_subscribers(people, workspace, skill, receiver):
    a, _ = active_hook(people, workspace, f"{receiver.origin}/a", skill)
    b, _ = active_hook(people, workspace, f"{receiver.origin}/b")
    release(people, skill, "v1")
    ids = set(HookDelivery.objects.values_list("event_id", flat=True))
    assert HookDelivery.objects.count() == 2 and len(ids) == 1


def test_outbound_disabled_records_nothing(people, workspace, skill, receiver, settings):
    active_hook(people, workspace, f"{receiver.origin}/in", skill)
    settings.HOOK_OUTBOUND_ENABLED = False
    release(people, skill, "v1")
    assert not HookDelivery.objects.exists()
    assert not Job.objects.filter(kind="hook.deliver").exists()


def test_outbox_rolls_back_with_a_failed_release(people, workspace, skill, receiver):
    active_hook(people, workspace, f"{receiver.origin}/in", skill)
    services.replace_draft(people["author"], skill, FILES)
    revision = services.freeze(people["author"], skill)
    services.review(people["reviewer"], revision, Review.Decision.APPROVE)
    with pytest.raises(services.PublishConflict):
        services.publish(people["maintainer"], skill, revision.digest, "sha256:" + "f" * 64)
    assert not HookDelivery.objects.exists()
    assert not Job.objects.filter(kind="hook.deliver").exists()


# Retries, failures, replay ----------------------------------------------------------


def test_failed_attempt_is_retried_and_the_release_stays(people, workspace, skill, receiver):
    _, secret = active_hook(people, workspace, f"{receiver.origin}/in", skill)
    receiver.responses = [500]
    digest = release(people, skill, "v1")
    run_pending()

    row = HookDelivery.objects.get()
    assert (row.status, row.attempts, row.last_status_code, row.last_error) == (
        "delivered",
        2,
        200,
        "",
    )
    assert len(receiver.requests) == 2
    assert receiver.requests[0]["body"] == receiver.requests[1]["body"]
    assert len(receiver.logical_events(secret)) == 1
    skill.refresh_from_db()
    assert skill.published_revision.digest == digest


def test_retries_are_bounded_and_record_the_last_error(
    people, workspace, skill, receiver, settings
):
    settings.HOOK_DELIVERY_MAX_ATTEMPTS = 3
    active_hook(people, workspace, f"{receiver.origin}/in", skill)
    receiver.responses = [503] * 10
    digest = release(people, skill, "v1")
    run_pending()

    row = HookDelivery.objects.get()
    assert (row.status, row.attempts, row.last_status_code) == ("failed", 3, 503)
    assert row.last_error == "HTTP 503"
    assert len(receiver.requests) == 3
    assert Job.objects.get(kind="hook.deliver").status == Job.Status.FAILED
    skill.refresh_from_db()
    assert skill.published_revision.digest == digest  # failure never touches the release


def test_unreachable_destination_is_a_recorded_failure(
    people, workspace, skill, receiver, settings
):
    settings.HOOK_DELIVERY_MAX_ATTEMPTS = 1
    active_hook(people, workspace, f"{receiver.origin}/in", skill)
    receiver.server.shutdown()
    receiver.server.server_close()
    release(people, skill, "v1")
    run_pending()
    row = HookDelivery.objects.get()
    assert row.status == "failed" and row.last_status_code is None
    assert "Error" in row.last_error


def test_replay_keeps_the_event_id_and_is_one_logical_event(people, workspace, skill, receiver):
    subscription, secret = active_hook(people, workspace, f"{receiver.origin}/in", skill)
    release(people, skill, "v1")
    run_pending()
    row = HookDelivery.objects.get()

    for name in ("author", "reviewer", "reader"):
        with pytest.raises(Forbidden):
            hook_delivery.replay(people[name], row)
    hook_delivery.replay(people["maintainer"], row)
    with pytest.raises(hooks.HookInvalid):  # already waiting
        hook_delivery.replay(people["maintainer"], row)
    run_pending()

    first, second = receiver.requests
    assert first["body"] == second["body"]
    assert first["headers"]["Workshop-Event-Id"] == second["headers"]["Workshop-Event-Id"]
    assert len(receiver.logical_events(secret)) == 1
    row.refresh_from_db()
    assert (row.status, row.attempts) == ("delivered", 2)
    audit = subscription.audit.filter(action=HookAuditEvent.Action.REPLAY).get()
    assert audit.actor == people["maintainer"] and str(row.event_id) in audit.detail


def test_removed_destination_is_not_contacted(people, workspace, skill, receiver, settings):
    active_hook(people, workspace, f"{receiver.origin}/in", skill)
    release(people, skill, "v1")
    settings.HOOK_ALLOWED_DESTINATIONS = []
    run_pending()
    row = HookDelivery.objects.get()
    assert row.status == "failed" and "not approved" in row.last_error
    assert receiver.requests == []


def test_redirects_are_not_followed(people, workspace, skill, receiver, settings):
    settings.HOOK_DELIVERY_MAX_ATTEMPTS = 1
    active_hook(people, workspace, f"{receiver.origin}/in", skill)
    receiver.responses = [302]
    release(people, skill, "v1")
    run_pending()
    assert [r["path"] for r in receiver.requests] == ["/in"]
    row = HookDelivery.objects.get()
    assert row.status == "failed" and "redirects are not followed" in row.last_error


def test_disabling_the_hook_cancels_pending_deliveries(people, workspace, skill, receiver):
    subscription, _ = active_hook(people, workspace, f"{receiver.origin}/in", skill)
    release(people, skill, "v1")
    hooks.disable(people["maintainer"], subscription)
    run_pending()
    assert HookDelivery.objects.get().status == "cancelled"
    assert receiver.requests == []


# Secret rotation --------------------------------------------------------------------


def test_rotation_signs_with_both_secrets_during_the_grace_period(
    people, workspace, skill, receiver
):
    subscription, old = active_hook(people, workspace, f"{receiver.origin}/in", skill)
    with pytest.raises(Forbidden):
        hook_delivery.rotate_secret(people["author"], subscription)
    new = hook_delivery.rotate_secret(people["maintainer"], subscription)
    assert new != old
    release(people, skill, "v1")
    run_pending()
    header = receiver.requests[-1]["headers"]["Workshop-Signature"]
    body = receiver.requests[-1]["body"]
    assert header.count("v1=") == 2
    assert signing.verify(header, old, body) and signing.verify(header, new, body)

    # After the grace period only the new secret signs.
    subscription.secrets.filter(value=old).update(expires_at=timezone.now() - timedelta(1))
    release(people, skill, "v2")
    run_pending()
    header = receiver.requests[-1]["headers"]["Workshop-Signature"]
    body = receiver.requests[-1]["body"]
    assert header.count("v1=") == 1
    assert signing.verify(header, new, body) and not signing.verify(header, old, body)
    assert subscription.audit.filter(action=HookAuditEvent.Action.ROTATE).count() == 1


def test_signature_rejects_stale_timestamps():
    header = signing.signature("s", 1000, b"{}")
    assert signing.verify(header, "s", b"{}", now=1100)
    assert not signing.verify(header, "s", b"{}", now=1000 + 301)
    assert not signing.verify(header, "s", b"{ }", now=1000)


# Web --------------------------------------------------------------------------------


def browser(user) -> Client:
    client = Client()
    client.force_login(user)
    return client


def test_web_lists_deliveries_and_replays_and_rotates(people, workspace, skill, receiver):
    subscription, _ = active_hook(people, workspace, f"{receiver.origin}/in", skill)
    release(people, skill, "v1")
    run_pending()
    row = HookDelivery.objects.get()
    kwargs = {"slug": workspace.slug, "pk": subscription.pk}
    detail = reverse("web:hook_detail", kwargs=kwargs)

    page = browser(people["maintainer"]).get(detail).content.decode()
    assert str(row.event_id) in page and "Replay" in page and "Rotate secret" in page
    author_page = browser(people["author"]).get(detail).content.decode()
    assert str(row.event_id) in author_page and "Replay" not in author_page

    replay = reverse("web:hook_replay", kwargs=kwargs)
    assert browser(people["author"]).post(replay, {"delivery": row.pk}).status_code == 403
    assert browser(people["maintainer"]).post(replay, {"delivery": row.pk}).status_code == 302
    assert HookDelivery.objects.get().status == "pending"

    rotate = reverse("web:hook_rotate", kwargs=kwargs)
    response = browser(people["maintainer"]).post(rotate)
    secret = subscription.secrets.order_by("-id").first().value
    assert response.status_code == 200 and secret in response.content.decode()
    assert secret not in browser(people["maintainer"]).get(detail).content.decode()
    assert browser(people["reader"]).post(rotate).status_code == 404


def test_compatibility_page_lists_adapters():
    page = Client().get(reverse("web:hook_compatibility")).content.decode()
    for text in ("claude-code", "generic", "webhook", "skill.invoked", "release.rolled_back"):
        assert text in page
    assert "unavailable" in page


def test_subscription_query_ignores_inactive_hooks(people, workspace, skill, receiver):
    subscription, _ = hooks.create_subscription(
        people["author"], workspace, "draft", skill, "release.published", {"url": receiver.origin}
    )
    release(people, skill, "v1")
    assert not HookDelivery.objects.exists()
    assert list(hook_delivery.subscribers(skill, "release.published")) == []
    assert HookSubscription.objects.count() == 1
