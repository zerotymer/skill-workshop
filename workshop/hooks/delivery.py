"""Outbound hook delivery: outbox, signed webhooks, retries, replay, rotation (BL-04).

- `record_release` runs inside the publish/rollback transaction. For every active
  subscription to the event it writes a `HookDelivery` and its `hook.deliver` job, so
  both commit or vanish with the release. Workers only see committed jobs.
- `deliver` (the job handler) POSTs the stored body. It re-checks the allow-list,
  never follows redirects and ignores proxy environment variables. Only 2xx counts.
  Failures are recorded on the delivery and retried up to the job's attempt limit;
  they never touch the release.
- `replay` sends a delivery again with the same event ID and body.
- `rotate_secret` adds a secret; the previous ones keep signing for a grace period.
"""

import json
import secrets
import time
import urllib.error
import urllib.request
import uuid
from datetime import timedelta
from urllib.parse import urlsplit

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from workshop.access.policy import Action, require_in_scope
from workshop.jobs import queue
from workshop.jobs.handlers import PermanentFailure

from . import events, signing
from .models import HookAuditEvent, HookDelivery, HookSecret, HookSubscription
from .services import HookInvalid, validate

JOB_KIND = "hook.deliver"
USER_AGENT = "skill-workshop-hooks/1"
RELEASE_EVENTS = {"publish": "release.published", "rollback": "release.rolled_back"}


class DeliveryError(RuntimeError):
    """A failed attempt; the job retries it while attempts remain."""


def body_bytes(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()


# Outbox -----------------------------------------------------------------------------


def subscribers(skill, event_type: str):
    """Active subscriptions to `event_type` that cover `skill`."""
    return (
        HookSubscription.objects.filter(
            workspace_id=skill.workspace_id,
            active_version__isnull=False,
            active_version__event_type=event_type,
        )
        .filter(Q(skill__isnull=True) | Q(skill=skill))
        .select_related("active_version")
        .order_by("id")
    )


def record_release(release_event) -> list[HookDelivery]:
    """Write outbox rows and delivery jobs for one release event, in its transaction."""
    if not settings.HOOK_OUTBOUND_ENABLED:
        return []
    skill = release_event.skill
    event_type = RELEASE_EVENTS[release_event.action]
    rows = list(subscribers(skill, event_type))
    if not rows:
        return []
    payload = events.envelope(
        event_type,
        workspace_id=skill.workspace_id,
        skill_id=skill.pk,
        package_digest=release_event.new_digest,
        data={
            "skill": skill.name,
            "action": release_event.action,
            "previous_digest": release_event.old_digest or None,
        },
        event_id=str(uuid.uuid4()),  # one logical event, shared by every subscriber
        occurred_at=release_event.created_at,
    )
    body = body_bytes(payload).decode()
    created = []
    for subscription in rows:
        delivery = HookDelivery.objects.create(
            subscription=subscription,
            version=subscription.active_version,
            event_id=payload["event_id"],
            event_type=event_type,
            body=body,
        )
        _enqueue(delivery, release_event.actor)
        created.append(delivery)
    return created


def _enqueue(delivery: HookDelivery, requested_by):
    return queue.enqueue(
        JOB_KIND,
        {"delivery": delivery.pk},
        f"hook-delivery:{delivery.pk}",
        requested_by,
        max_attempts=settings.HOOK_DELIVERY_MAX_ATTEMPTS,
    )


# Secrets ----------------------------------------------------------------------------


def active_secrets(subscription, now=None) -> list[str]:
    now = now or timezone.now()
    rows = subscription.secrets.filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
    return list(rows.order_by("-created_at", "-id").values_list("value", flat=True))


@transaction.atomic
def rotate_secret(actor, subscription) -> str:
    """Issue a new secret (returned once); current secrets expire after the grace period."""
    locked = HookSubscription.objects.select_for_update().get(pk=subscription.pk)
    require_in_scope(actor, Action.PUBLISH, locked.workspace, locked.skill)
    now = timezone.now()
    grace = now + timedelta(seconds=settings.HOOK_SECRET_ROTATION_GRACE_SECONDS)
    locked.secrets.filter(Q(expires_at__isnull=True) | Q(expires_at__gt=grace)).update(
        expires_at=grace
    )
    value = secrets.token_urlsafe(32)
    HookSecret.objects.create(subscription=locked, value=value)
    HookAuditEvent.objects.create(
        subscription=locked,
        actor=actor,
        action=HookAuditEvent.Action.ROTATE,
        detail=f"previous secrets valid until {grace.isoformat(timespec='seconds')}",
    )
    return value


# Sending ----------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a 3xx surfaces as an HTTPError instead of being followed


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def headers_for(delivery: HookDelivery, secret_values: list[str], timestamp: int) -> dict:
    return {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        "Workshop-Event": delivery.event_type,
        "Workshop-Event-Id": str(delivery.event_id),
        "Workshop-Delivery": str(delivery.pk),
        "Workshop-Signature": signing.signatures(secret_values, timestamp, delivery.body.encode()),
    }


def _post(url: str, body: bytes, headers: dict, timeout: int) -> int:
    if urlsplit(url).scheme not in {"http", "https"}:  # validate() already ensures this
        raise ValueError("destination must be http(s)")
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")  # noqa: S310
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code


def _finish(delivery, **fields):
    for key, value in fields.items():
        setattr(delivery, key, value)
    delivery.save(update_fields=list(fields))


def deliver(job) -> dict:
    delivery = HookDelivery.objects.select_related("subscription", "version").get(
        pk=job.payload["delivery"]
    )
    if delivery.status != HookDelivery.Status.PENDING:
        return {"delivery": delivery.pk, "status": delivery.status, "skipped": True}
    subscription = delivery.subscription
    if not settings.HOOK_OUTBOUND_ENABLED or subscription.active_version_id is None:
        reason = "outbound hooks are disabled" if subscription.active_version_id else "hook off"
        _finish(delivery, status=HookDelivery.Status.CANCELLED, last_error=reason)
        return {"delivery": delivery.pk, "status": delivery.status}

    config, errors = validate(delivery.event_type, delivery.version.config)
    now = timezone.now()
    if errors:  # e.g. the destination was removed from the allow-list
        _finish(
            delivery,
            status=HookDelivery.Status.FAILED,
            attempts=delivery.attempts + 1,
            last_attempt_at=now,
            last_status_code=None,
            last_error="; ".join(errors),
        )
        raise PermanentFailure("; ".join(errors))

    headers = headers_for(delivery, active_secrets(subscription, now), int(time.time()))
    status, error = None, ""
    try:
        status = _post(config["url"], delivery.body.encode(), headers, config["timeout_seconds"])
        if not 200 <= status < 300:
            error = f"HTTP {status}"
            if 300 <= status < 400:
                error += " (redirects are not followed)"
    except (OSError, ValueError) as exc:  # connection, TLS, timeout, malformed URL
        error = f"{type(exc).__name__}: {exc}"[:2000]

    final = job.attempts >= job.max_attempts
    if not error:
        _finish(
            delivery,
            status=HookDelivery.Status.DELIVERED,
            attempts=delivery.attempts + 1,
            last_attempt_at=now,
            last_status_code=status,
            last_error="",
            delivered_at=timezone.now(),
        )
        return {"delivery": delivery.pk, "status": delivery.status, "http_status": status}
    _finish(
        delivery,
        status=HookDelivery.Status.FAILED if final else HookDelivery.Status.PENDING,
        attempts=delivery.attempts + 1,
        last_attempt_at=now,
        last_status_code=status,
        last_error=error,
    )
    raise DeliveryError(error)


# Replay -----------------------------------------------------------------------------


@transaction.atomic
def replay(actor, delivery: HookDelivery) -> HookDelivery:
    """Send a delivery again with the same event ID and body (Maintainer)."""
    locked = HookDelivery.objects.select_for_update().get(pk=delivery.pk)
    subscription = locked.subscription
    require_in_scope(actor, Action.PUBLISH, subscription.workspace, subscription.skill)
    if not settings.HOOK_OUTBOUND_ENABLED:
        raise HookInvalid(["outbound hooks are disabled"])
    if locked.status == HookDelivery.Status.PENDING:
        raise HookInvalid(["this delivery is already waiting to be sent"])
    locked.status = HookDelivery.Status.PENDING
    locked.save(update_fields=["status"])
    _enqueue(locked, actor)
    HookAuditEvent.objects.create(
        subscription=subscription,
        actor=actor,
        action=HookAuditEvent.Action.REPLAY,
        version=locked.version,
        detail=f"event {locked.event_id}",
    )
    return locked
