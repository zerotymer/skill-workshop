"""Queue operations with renewable leases (SPEC §10 BL-02).

- `enqueue` pins the input digest and reuses an active job for the same input.
- `claim` takes one runnable job with SELECT … FOR UPDATE SKIP LOCKED: queued work
  that is due, or running work whose lease has expired (its worker died).
- `renew` extends a lease, but only for its current owner.
- `complete` and `fail` record the outcome only for the current lease owner, so a
  worker that lost its lease cannot overwrite the result: one terminal result per job.

`now` is injectable so lease expiry can be tested without waiting.
"""

from datetime import datetime, timedelta

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from .models import Job


class LeaseLost(RuntimeError):
    """The worker no longer owns the job; its result is discarded."""


def _now(now: datetime | None) -> datetime:
    return now or timezone.now()


def enqueue(kind: str, payload: dict, input_digest: str, requested_by, *, max_attempts=3) -> Job:
    active = Job.objects.filter(kind=kind, input_digest=input_digest, status__in=Job.ACTIVE)
    existing = active.first()
    if existing is not None:
        return existing
    try:
        with transaction.atomic():
            return Job.objects.create(
                kind=kind,
                payload=payload,
                input_digest=input_digest,
                requested_by=requested_by,
                max_attempts=max_attempts,
                available_at=timezone.now(),
            )
    except IntegrityError:  # queued concurrently by someone else
        return active.get()


def claim(
    worker_id: str, lease_seconds: float, *, now: datetime | None = None, pk: int | None = None
) -> Job | None:
    """Claim one runnable job; with `pk`, only that job (for running it inline)."""
    now = _now(now)
    with transaction.atomic():
        runnable = Job.objects.select_for_update(skip_locked=True).filter(
            Q(status=Job.Status.QUEUED, available_at__lte=now)
            | Q(status=Job.Status.RUNNING, lease_expires_at__lt=now)
        )
        if pk is not None:
            runnable = runnable.filter(pk=pk)
        job = runnable.order_by("available_at", "id").first()
        if job is None:
            return None
        if job.attempts >= job.max_attempts:
            # Its last attempt's worker died: give up instead of running again.
            job.status = Job.Status.FAILED
            job.error = job.error or "lease expired on the final attempt"
            job.lease_owner, job.lease_expires_at, job.finished_at = "", None, now
            job.save()
            return claim(worker_id, lease_seconds, now=now, pk=pk)
        job.status = Job.Status.RUNNING
        job.attempts += 1
        job.lease_owner = worker_id
        job.lease_expires_at = now + timedelta(seconds=lease_seconds)
        job.started_at = job.started_at or now
        job.save()
        return job


def renew(job: Job, worker_id: str, lease_seconds: float, *, now: datetime | None = None) -> bool:
    now = _now(now)
    updated = Job.objects.filter(
        pk=job.pk, status=Job.Status.RUNNING, lease_owner=worker_id
    ).update(lease_expires_at=now + timedelta(seconds=lease_seconds))
    return updated == 1


def _owned(job: Job, worker_id: str) -> Job:
    locked = Job.objects.select_for_update().get(pk=job.pk)
    if locked.status != Job.Status.RUNNING or locked.lease_owner != worker_id:
        raise LeaseLost(f"job {job.pk} is no longer leased to {worker_id}")
    return locked


@transaction.atomic
def complete(job: Job, worker_id: str, result: dict, *, now: datetime | None = None) -> Job:
    locked = _owned(job, worker_id)
    locked.status = Job.Status.SUCCEEDED
    locked.result = result
    locked.error = ""
    locked.lease_owner, locked.lease_expires_at, locked.finished_at = "", None, _now(now)
    locked.save()
    return locked


@transaction.atomic
def fail(
    job: Job,
    worker_id: str,
    error: str,
    *,
    retry: bool = True,
    backoff_seconds: float = 5,
    now: datetime | None = None,
) -> Job:
    """Record a failed attempt: retry later if allowed and attempts remain, else stop."""
    now = _now(now)
    locked = _owned(job, worker_id)
    locked.error = error
    locked.lease_owner, locked.lease_expires_at = "", None
    if retry and locked.attempts < locked.max_attempts:
        locked.status = Job.Status.QUEUED
        locked.available_at = now + timedelta(seconds=backoff_seconds * locked.attempts)
    else:
        locked.status = Job.Status.FAILED
        locked.finished_at = now
    locked.save()
    return locked
