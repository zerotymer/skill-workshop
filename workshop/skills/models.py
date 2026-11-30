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

    # Users who deleted files since the last freeze; changed files track their own.
    removal_contributors = models.ManyToManyField(
        settings.AUTH_USER_MODEL, related_name="+", blank=True
    )

    def __str__(self) -> str:
        return f"draft of {self.skill_id}"


class DraftFile(models.Model):
    draft = models.ForeignKey(Draft, on_delete=models.CASCADE, related_name="files")
    path = models.CharField(max_length=1024)
    blob = models.ForeignKey(Blob, on_delete=models.PROTECT, related_name="+")
    # Everyone who added or changed this path while it stayed in the draft.
    contributors = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name="+", blank=True)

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
    # Users who edited this tree; they may not approve it (SPEC §6).
    contributors = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name="+", blank=True)
    # Explicit public release (SPEC §7), independent of publication. New revisions are private.
    is_public = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["skill", "digest"], name="unique_skill_digest"),
        ]

    def __str__(self) -> str:
        return f"{self.skill.name}@{self.digest}"


class PackageArchive(models.Model):
    """A ZIP of a revision, built once and then served byte for byte.

    `package` is the SPEC §5 `package.zip` with the skill name as root directory.
    `flat` has `SKILL.md` at the archive root, the layout the `skills` CLI requires for
    well-known `archive` entries (SPEC §10 BL-05); the discovery index publishes the
    SHA-256 of these exact bytes, so storing them keeps index and download in step.
    """

    class Layout(models.TextChoices):
        PACKAGE = "package"
        FLAT = "flat"

    revision = models.ForeignKey(
        "PackageRevision", on_delete=models.PROTECT, related_name="archives"
    )
    layout = models.CharField(max_length=16, choices=Layout.choices)
    blob = models.ForeignKey(Blob, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["revision", "layout"], name="unique_archive_layout"),
        ]

    def __str__(self) -> str:
        return f"{self.revision.digest} {self.layout} → {self.blob_id}"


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


class AppendOnlyModel(models.Model):
    """Rows are created once and never modified or deleted through the model API."""

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise AppendOnlyError(f"{type(self).__name__} rows cannot be modified")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError(f"{type(self).__name__} rows cannot be deleted")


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


class Review(models.Model):
    """Append-only review decision bound to one frozen revision (and so to its digest)."""

    class Decision(models.TextChoices):
        APPROVE = "approve"
        REQUEST_CHANGES = "request_changes"

    revision = models.ForeignKey(PackageRevision, on_delete=models.PROTECT, related_name="reviews")
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decision = models.CharField(max_length=16, choices=Decision.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.decision} {self.revision.digest}"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise AppendOnlyError("reviews cannot be modified")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError("reviews cannot be deleted")


class VisibilityEvent(AppendOnlyModel):
    """Audit record of every public release or withdrawal of a revision (SPEC §7)."""

    revision = models.ForeignKey(
        PackageRevision, on_delete=models.PROTECT, related_name="visibility_events"
    )
    public = models.BooleanField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{'public' if self.public else 'withdrawn'} {self.revision.digest}"
