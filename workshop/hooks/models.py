"""Hook subscriptions, versioned definitions, reviews and secrets (SPEC §10 BL-03).

Everything here lives in the database, never in an installable package, so hooks
can change without touching any package digest.
"""

from django.conf import settings
from django.db import models

from workshop.skills.models import AppendOnlyModel


class HookSubscription(models.Model):
    """A workspace-scoped (skill is null) or skill-scoped hook."""

    workspace = models.ForeignKey(
        "accounts.Workspace", on_delete=models.PROTECT, related_name="hook_subscriptions"
    )
    skill = models.ForeignKey(
        "skills.Skill", on_delete=models.PROTECT, null=True, blank=True, related_name="hooks"
    )
    name = models.CharField(max_length=100)
    active_version = models.ForeignKey(
        "HookVersion", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self) -> str:
        return self.name

    @property
    def scope_label(self) -> str:
        return f"skill:{self.skill.name}" if self.skill_id else "workspace"


class HookVersion(AppendOnlyModel):
    """An immutable hook definition: the event it listens to and its handler config."""

    subscription = models.ForeignKey(
        HookSubscription, on_delete=models.PROTECT, related_name="versions"
    )
    number = models.PositiveIntegerField()
    event_type = models.CharField(max_length=64)
    config = models.JSONField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(fields=["subscription", "number"], name="unique_hook_version"),
        ]

    def __str__(self) -> str:
        return f"{self.subscription} v{self.number}"


class HookReview(AppendOnlyModel):
    class Decision(models.TextChoices):
        APPROVE = "approve"
        REQUEST_CHANGES = "request_changes"

    version = models.ForeignKey(HookVersion, on_delete=models.PROTECT, related_name="reviews")
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decision = models.CharField(max_length=16, choices=Decision.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.decision} {self.version}"


class HookSecret(models.Model):
    """A signing secret. Server-side only; shown once when created.

    Rotation adds a new secret and gives the previous ones an expiry, so both sign
    deliveries during the grace period (BL-04).
    """

    subscription = models.ForeignKey(
        HookSubscription, on_delete=models.CASCADE, related_name="secrets"
    )
    value = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"secret for {self.subscription}"


class HookAuditEvent(AppendOnlyModel):
    class Action(models.TextChoices):
        CREATE = "create"
        VERSION = "version"
        REVIEW = "review"
        ACTIVATE = "activate"
        DISABLE = "disable"
        ROTATE = "rotate"
        REPLAY = "replay"

    subscription = models.ForeignKey(
        HookSubscription, on_delete=models.PROTECT, related_name="audit"
    )
    action = models.CharField(max_length=16, choices=Action.choices)
    version = models.ForeignKey(
        HookVersion, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    detail = models.CharField(max_length=200, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.action} {self.subscription}"


class HookDelivery(models.Model):
    """Outbox record: one event for one subscription (SPEC §10 hook contract, BL-04).

    Written in the release transaction together with its delivery job. The body is
    fixed when recorded, so retries and replays send the same bytes and event ID.
    """

    class Status(models.TextChoices):
        PENDING = "pending"
        DELIVERED = "delivered"
        FAILED = "failed"
        CANCELLED = "cancelled"

    subscription = models.ForeignKey(
        HookSubscription, on_delete=models.PROTECT, related_name="deliveries"
    )
    version = models.ForeignKey(HookVersion, on_delete=models.PROTECT, related_name="+")
    event_id = models.UUIDField()
    event_type = models.CharField(max_length=64)
    body = models.TextField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveIntegerField(default=0)
    last_status_code = models.PositiveIntegerField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["subscription", "event_id"], name="unique_delivery_event"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.event_type} {self.event_id} -> {self.subscription}"


class AgentObservation(AppendOnlyModel):
    """An agent-reported event such as `skill.invoked` (BL-04), deduplicated by
    source (the reporting service identity) and event ID."""

    source = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    event_id = models.UUIDField()
    event_type = models.CharField(max_length=64)
    client = models.CharField(max_length=64)
    workspace = models.ForeignKey("accounts.Workspace", on_delete=models.PROTECT, related_name="+")
    skill = models.ForeignKey("skills.Skill", on_delete=models.PROTECT, related_name="observations")
    revision = models.ForeignKey(
        "skills.PackageRevision", on_delete=models.PROTECT, related_name="observations"
    )
    occurred_at = models.DateTimeField()
    data = models.JSONField()
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-occurred_at", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["source", "event_id"], name="unique_observation"),
        ]

    def __str__(self) -> str:
        return f"{self.event_type} {self.skill_id}@{self.revision_id}"
