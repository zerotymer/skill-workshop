"""Runtime evaluation profiles and requests (SPEC §10 BL-02).

A profile is what a Maintainer allows to run: an allow-listed image, a command and
limits. It is never edited; a change is a new profile. An evaluation pins one
revision and one profile to one job. Its outcome is the job's result, which only the
current lease owner can record, so there is exactly one terminal result.
"""

from django.conf import settings
from django.db import models

from workshop.skills.models import AppendOnlyModel


class EvaluationProfile(models.Model):
    workspace = models.ForeignKey(
        "accounts.Workspace", on_delete=models.PROTECT, related_name="evaluation_profiles"
    )
    skill = models.ForeignKey(
        "skills.Skill",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="evaluation_profiles",
    )
    name = models.CharField(max_length=100)
    image = models.CharField(max_length=255)
    command = models.JSONField()
    timeout_seconds = models.PositiveIntegerField()
    memory_mb = models.PositiveIntegerField()
    enabled = models.BooleanField(default=True)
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

    def spec(self) -> dict:
        """Everything that decides what runs; pinned into each evaluation."""
        return {
            "image": self.image,
            "command": list(self.command),
            "timeout_seconds": self.timeout_seconds,
            "memory_mb": self.memory_mb,
        }


class Evaluation(AppendOnlyModel):
    profile = models.ForeignKey(
        EvaluationProfile, on_delete=models.PROTECT, related_name="evaluations"
    )
    revision = models.ForeignKey(
        "skills.PackageRevision", on_delete=models.PROTECT, related_name="evaluations"
    )
    job = models.OneToOneField("jobs.Job", on_delete=models.PROTECT, related_name="evaluation")
    spec = models.JSONField()
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.profile} on {self.revision}"


class ProfileAuditEvent(AppendOnlyModel):
    class Action(models.TextChoices):
        CREATE = "create"
        DISABLE = "disable"

    profile = models.ForeignKey(EvaluationProfile, on_delete=models.PROTECT, related_name="audit")
    action = models.CharField(max_length=16, choices=Action.choices)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
