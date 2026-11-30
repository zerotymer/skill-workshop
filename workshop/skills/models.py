"""Skill packages, immutable revisions and release history (SPEC §3, §5)."""

from django.conf import settings
from django.db import models


class Blob(models.Model):
    """Original file bytes, deduplicated by SHA-256. Never grants access on its own."""

    sha256 = models.CharField(max_length=64, primary_key=True)
    size = models.PositiveBigIntegerField()
    content = models.BinaryField()

    def __str__(self) -> str:
        return self.sha256


class Skill(models.Model):
    workspace = models.ForeignKey(
        "accounts.Workspace", on_delete=models.PROTECT, related_name="skills"
    )
    name = models.CharField(max_length=64, unique=True)
    published_revision = models.ForeignKey(
        "PackageRevision",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class Draft(models.Model):
    """The mutable working copy of a skill. Changes freely until frozen."""

    skill = models.OneToOneField(Skill, on_delete=models.CASCADE, related_name="draft")
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    def __str__(self) -> str:
        return f"draft of {self.skill_id}"


class DraftFile(models.Model):
    draft = models.ForeignKey(Draft, on_delete=models.CASCADE, related_name="files")
    path = models.CharField(max_length=1024)
    blob = models.ForeignKey(Blob, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["draft", "path"], name="unique_draft_path"),
        ]

    def __str__(self) -> str:
        return self.path


class PackageRevision(models.Model):
    """A frozen, immutable package tree identified by its manifest digest."""

    skill = models.ForeignKey(Skill, on_delete=models.PROTECT, related_name="revisions")
    digest = models.CharField(max_length=71)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["skill", "digest"], name="unique_skill_digest"),
        ]

    def __str__(self) -> str:
        return f"{self.skill.name}@{self.digest}"


class RevisionFile(models.Model):
    revision = models.ForeignKey(PackageRevision, on_delete=models.PROTECT, related_name="files")
    path = models.CharField(max_length=1024)
    blob = models.ForeignKey(Blob, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["revision", "path"], name="unique_revision_path"),
        ]

    def __str__(self) -> str:
        return self.path


class AppendOnlyError(RuntimeError):
    pass


class ReleaseEvent(models.Model):
    """Append-only audit record of every publication pointer move."""

    class Action(models.TextChoices):
        PUBLISH = "publish"
        ROLLBACK = "rollback"

    skill = models.ForeignKey(Skill, on_delete=models.PROTECT, related_name="release_events")
    action = models.CharField(max_length=16, choices=Action.choices)
    old_digest = models.CharField(max_length=71, blank=True)
    new_digest = models.CharField(max_length=71)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.action} {self.new_digest}"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise AppendOnlyError("release events cannot be modified")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError("release events cannot be deleted")
