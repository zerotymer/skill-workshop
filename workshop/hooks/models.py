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
    """The subscription's signing secret. Server-side only; shown once at creation."""

    subscription = models.OneToOneField(
        HookSubscription, on_delete=models.CASCADE, related_name="secret"
    )
    value = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"secret for {self.subscription}"


class HookAuditEvent(AppendOnlyModel):
    class Action(models.TextChoices):
        CREATE = "create"
        VERSION = "version"
        REVIEW = "review"
        ACTIVATE = "activate"
        DISABLE = "disable"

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
