"""PostgreSQL job table for background work (SPEC §10 BL-02)."""

from django.conf import settings
from django.db import models
from django.db.models import Q


class Job(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued"
        RUNNING = "running"
        SUCCEEDED = "succeeded"
        FAILED = "failed"

    ACTIVE = (Status.QUEUED, Status.RUNNING)
    TERMINAL = (Status.SUCCEEDED, Status.FAILED)

    kind = models.CharField(max_length=64)
    payload = models.JSONField(default=dict)
    # The exact input the job was queued for; handlers refuse to run on anything else.
    input_digest = models.CharField(max_length=71)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.QUEUED)
    attempts = models.PositiveIntegerField(default=0)
    max_attempts = models.PositiveIntegerField(default=3)
    lease_owner = models.CharField(max_length=128, blank=True)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    available_at = models.DateTimeField()
    result = models.JSONField(null=True, blank=True)
    error = models.TextField(blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["status", "available_at"], name="job_claim_idx")]
        constraints = [
            # At most one active job per kind and input.
            models.UniqueConstraint(
                fields=["kind", "input_digest"],
                condition=Q(status__in=["queued", "running"]),
                name="unique_active_job_input",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.kind}#{self.pk} {self.status}"
