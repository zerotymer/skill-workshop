"""Hook authoring: subscriptions, immutable versions, review, activation, dry runs.

Permissions follow the hook's scope (`policy.can_in_scope`): Authors create and add
versions, Reviewers approve versions they did not write, Maintainers activate an
approved version or disable the hook. Only candidate viewers can see hooks.
Dry runs never open a network connection. Delivery lives in `delivery.py` (BL-04).
"""

import json
import secrets
import time
from urllib.parse import urlsplit

from django.conf import settings
from django.db import transaction
from django.db.models import Max

from workshop.access.policy import Action, Forbidden, NotVisible, can_in_scope, require_in_scope

from . import events, signing
from .models import HookAuditEvent, HookReview, HookSecret, HookSubscription, HookVersion

MIN_TIMEOUT, MAX_TIMEOUT, DEFAULT_TIMEOUT = 1, 30, 10


class HookInvalid(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


def validate(event_type: str, config: dict) -> tuple[dict, list[str]]:
    """Normalize a handler configuration and list everything wrong with it."""
    errors: list[str] = []
    if event_type not in events.EVENTS:
        errors.append(f"unsupported event {event_type!r}; use one of {sorted(events.EVENTS)}")
    unknown = set(config) - {"url", "timeout_seconds"}
    if unknown:
        errors.append(f"unknown settings: {', '.join(sorted(unknown))}")
    url = str(config.get("url", "")).strip()
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        errors.append("url must be an absolute http(s) URL")
    elif parts.username or parts.password:
        errors.append("url must not contain credentials")
    else:
        origin = f"{parts.scheme}://{parts.netloc}".lower()
        if origin not in [o.lower() for o in settings.HOOK_ALLOWED_DESTINATIONS]:
            errors.append(f"destination {origin} is not approved by an administrator")
    try:
        timeout = int(config.get("timeout_seconds", DEFAULT_TIMEOUT))
        if not MIN_TIMEOUT <= timeout <= MAX_TIMEOUT:
            raise ValueError
    except TypeError, ValueError:
        errors.append(f"timeout_seconds must be {MIN_TIMEOUT}-{MAX_TIMEOUT}")
        timeout = DEFAULT_TIMEOUT
    return {"url": url, "timeout_seconds": timeout}, errors


def _audit(subscription, actor, action, version=None, detail=""):
    HookAuditEvent.objects.create(
        subscription=subscription, actor=actor, action=action, version=version, detail=detail
    )


# Visibility -----------------------------------------------------------------------


def visible_subscriptions(actor, workspace):
    rows = HookSubscription.objects.filter(workspace=workspace).select_related(
        "skill", "active_version"
    )
    return [s for s in rows if can_in_scope(actor, Action.READ_CANDIDATE, workspace, s.skill)]


def get_visible_subscription(actor, workspace, pk: int) -> HookSubscription:
    subscription = (
        HookSubscription.objects.filter(workspace=workspace, pk=pk)
        .select_related("skill", "active_version", "workspace")
        .first()
    )
    if subscription is None or not can_in_scope(
        actor, Action.READ_CANDIDATE, workspace, subscription.skill
    ):
        raise NotVisible(pk)
    return subscription


# Authoring ------------------------------------------------------------------------


@transaction.atomic
def create_subscription(actor, workspace, name: str, skill, event_type: str, config: dict):
    """Create a hook with version 1 and a fresh signing secret, returned once."""
    require_in_scope(actor, Action.EDIT_HOOK, workspace, skill)
    if skill is not None and skill.workspace_id != workspace.pk:
        raise HookInvalid(["skill belongs to another workspace"])
    clean, errors = validate(event_type, config)
    if not name.strip():
        errors.append("name is required")
    if errors:
        raise HookInvalid(errors)
    subscription = HookSubscription.objects.create(
        workspace=workspace, skill=skill, name=name.strip(), created_by=actor
    )
    version = HookVersion.objects.create(
        subscription=subscription, number=1, event_type=event_type, config=clean, created_by=actor
    )
    secret = secrets.token_urlsafe(32)
    HookSecret.objects.create(subscription=subscription, value=secret)
    _audit(subscription, actor, HookAuditEvent.Action.CREATE, version)
    return subscription, secret


@transaction.atomic
def add_version(actor, subscription, event_type: str, config: dict) -> HookVersion:
    require_in_scope(actor, Action.EDIT_HOOK, subscription.workspace, subscription.skill)
    clean, errors = validate(event_type, config)
    if errors:
        raise HookInvalid(errors)
    locked = HookSubscription.objects.select_for_update().get(pk=subscription.pk)
    number = (locked.versions.aggregate(n=Max("number"))["n"] or 0) + 1
    version = HookVersion.objects.create(
        subscription=locked, number=number, event_type=event_type, config=clean, created_by=actor
    )
    _audit(locked, actor, HookAuditEvent.Action.VERSION, version)
    return version


def latest_review(version: HookVersion) -> HookReview | None:
    return version.reviews.order_by("-created_at", "-id").first()


def is_approved(version: HookVersion) -> bool:
    review = latest_review(version)
    return bool(
        review is not None
        and review.decision == HookReview.Decision.APPROVE
        and review.reviewer_id != version.created_by_id
    )


@transaction.atomic
def review(actor, version: HookVersion, decision: str) -> HookReview:
    subscription = version.subscription
    require_in_scope(actor, Action.REVIEW, subscription.workspace, subscription.skill)
    if decision not in HookReview.Decision.values:
        raise ValueError(f"unknown decision {decision!r}")
    if decision == HookReview.Decision.APPROVE and version.created_by_id == actor.pk:
        raise Forbidden("the author of a hook version cannot approve it")
    result = HookReview.objects.create(version=version, reviewer=actor, decision=decision)
    _audit(subscription, actor, HookAuditEvent.Action.REVIEW, version, decision)
    return result


@transaction.atomic
def activate(actor, version: HookVersion) -> None:
    subscription = HookSubscription.objects.select_for_update().get(pk=version.subscription_id)
    require_in_scope(actor, Action.PUBLISH, subscription.workspace, subscription.skill)
    if not is_approved(version):
        raise HookInvalid([f"version {version.number} has not been approved"])
    _, errors = validate(version.event_type, version.config)  # the allow-list may have changed
    if errors:
        raise HookInvalid(errors)
    subscription.active_version = version
    subscription.save(update_fields=["active_version"])
    _audit(subscription, actor, HookAuditEvent.Action.ACTIVATE, version)


@transaction.atomic
def disable(actor, subscription) -> None:
    locked = HookSubscription.objects.select_for_update().get(pk=subscription.pk)
    require_in_scope(actor, Action.PUBLISH, locked.workspace, locked.skill)
    if locked.active_version_id is None:
        return
    previous = locked.active_version
    locked.active_version = None
    locked.save(update_fields=["active_version"])
    _audit(locked, actor, HookAuditEvent.Action.DISABLE, previous)


# Dry run --------------------------------------------------------------------------


def dry_run(actor, workspace, skill, event_type: str, config: dict, subscription=None) -> dict:
    """What a delivery would send, without sending it: payload, headers and errors.

    Works for a saved version or for an unsaved configuration. Opens no connection.
    """
    require_in_scope(actor, Action.READ_CANDIDATE, workspace, skill)
    clean, errors = validate(event_type, config)
    event = event_type if event_type in events.EVENTS else "release.published"
    payload = events.example_payload(event, workspace, skill)
    body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    from .delivery import active_secrets

    secret_values = active_secrets(subscription) if subscription is not None else []
    timestamp = int(time.time())
    return {
        "delivered": False,
        "destination": clean["url"],
        "errors": errors,
        "payload": payload,
        "headers": {
            "Content-Type": "application/json",
            "Workshop-Event": event,
            "Workshop-Event-Id": payload["event_id"],
            "Workshop-Signature": signing.signatures(
                secret_values or ["dry-run-secret"], timestamp, body
            ),
        },
    }
