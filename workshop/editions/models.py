"""Translated summaries and static reader editions (SPEC §4, §5)."""

import hashlib
import json

from django.conf import settings
from django.db import models

from workshop.skills.models import AppendOnlyModel, Blob, PackageRevision


class Decision(models.TextChoices):
    APPROVE = "approve"
    REQUEST_CHANGES = "request_changes"


class Summary(models.Model):
    """A locale's summary of one file in one package revision. Editable until approved."""

    revision = models.ForeignKey(
        PackageRevision, on_delete=models.PROTECT, related_name="summaries"
    )
    locale = models.CharField(max_length=16)
    path = models.CharField(max_length=1024)
    sections = models.JSONField(default=dict)
    source_sha256 = models.CharField(max_length=64)  # the summarized file's original bytes
    generator = models.CharField(max_length=64, default="manual")
    contributors = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name="+", blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["revision", "locale", "path"], name="unique_summary_target"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.locale}:{self.path}"

    @property
    def is_empty(self) -> bool:
        return not any(str(v).strip() for v in self.sections.values())

    def content_sha256(self) -> str:
        """Hash of exactly what a reviewer approves: the sections and the source file."""
        canonical = json.dumps(
            {"sections": self.sections, "source_sha256": self.source_sha256},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class SummaryReview(AppendOnlyModel):
    summary = models.ForeignKey(Summary, on_delete=models.PROTECT, related_name="reviews")
    content_sha256 = models.CharField(max_length=64)
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decision = models.CharField(max_length=16, choices=Decision.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.decision} {self.summary}"


class ReaderEdition(models.Model):
    """An immutable static file tree identified by its edition digest."""

    digest = models.CharField(max_length=71, unique=True)
    revision = models.ForeignKey(PackageRevision, on_delete=models.PROTECT, related_name="editions")
    locale = models.CharField(max_length=16)
    renderer_version = models.CharField(max_length=64)
    contributors = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name="+", blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return self.digest


class EditionFile(models.Model):
    edition = models.ForeignKey(ReaderEdition, on_delete=models.PROTECT, related_name="files")
    path = models.CharField(max_length=1100)
    blob = models.ForeignKey(Blob, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["edition", "path"], name="unique_edition_path"),
        ]

    def __str__(self) -> str:
        return self.path


class EditionReview(AppendOnlyModel):
    edition = models.ForeignKey(ReaderEdition, on_delete=models.PROTECT, related_name="reviews")
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    decision = models.CharField(max_length=16, choices=Decision.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.decision} {self.edition.digest}"


class CurrentEdition(models.Model):
    """The published reader edition of one package revision in one locale."""

    revision = models.ForeignKey(
        PackageRevision, on_delete=models.PROTECT, related_name="current_editions"
    )
    locale = models.CharField(max_length=16)
    edition = models.ForeignKey(ReaderEdition, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["revision", "locale"], name="unique_current_edition"),
        ]

    def __str__(self) -> str:
        return f"{self.locale} → {self.edition.digest}"


class EditionReleaseEvent(AppendOnlyModel):
    revision = models.ForeignKey(
        PackageRevision, on_delete=models.PROTECT, related_name="edition_events"
    )
    locale = models.CharField(max_length=16)
    old_digest = models.CharField(max_length=71, blank=True)
    new_digest = models.CharField(max_length=71)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.locale} {self.new_digest}"
