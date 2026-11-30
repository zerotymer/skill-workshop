"""Lease semantics of the job queue (SPEC §10 BL-02). The clock is injected."""

from datetime import timedelta

import pytest
from django.utils import timezone

from workshop.jobs import queue
from workshop.jobs.models import Job
from workshop.jobs.worker import Worker, run_pending

pytestmark = pytest.mark.django_db
LEASE = 30


@pytest.fixture
def user(make_user):
    return make_user("requester")


def later(seconds: float):
    return timezone.now() + timedelta(seconds=seconds)


def test_enqueue_reuses_the_active_job_for_the_same_input(user):
    first = queue.enqueue("noop", {}, "sha256:" + "a" * 64, user)
    assert queue.enqueue("noop", {}, "sha256:" + "a" * 64, user).pk == first.pk
    other = queue.enqueue("noop", {}, "sha256:" + "b" * 64, user)
    assert other.pk != first.pk
    run_pending()
    assert queue.enqueue("noop", {}, "sha256:" + "a" * 64, user).pk != first.pk


def test_expired_lease_is_reclaimed_and_only_the_owner_finishes(user):
    job = queue.enqueue("noop", {}, "sha256:" + "c" * 64, user)
    held = queue.claim("worker-a", LEASE)
    assert held.pk == job.pk and held.attempts == 1 and held.lease_owner == "worker-a"

    # While the lease is valid nobody else gets the job.
    assert queue.claim("worker-b", LEASE, now=later(LEASE - 1)) is None

    # worker-a dies; after expiry worker-b takes over.
    taken = queue.claim("worker-b", LEASE, now=later(LEASE + 1))
    assert taken.pk == job.pk and taken.attempts == 2 and taken.lease_owner == "worker-b"

    # The old worker can neither renew nor record a result.
    assert not queue.renew(held, "worker-a", LEASE)
    with pytest.raises(queue.LeaseLost):
        queue.complete(held, "worker-a", {"from": "a"})
    with pytest.raises(queue.LeaseLost):
        queue.fail(held, "worker-a", "late failure")

    done = queue.complete(taken, "worker-b", {"from": "b"})
    assert done.status == Job.Status.SUCCEEDED and done.result == {"from": "b"}
    with pytest.raises(queue.LeaseLost):  # one terminal result per job
        queue.complete(taken, "worker-b", {"again": True})
    assert Job.objects.get(pk=job.pk).result == {"from": "b"}


def test_failures_retry_with_backoff_then_stop(user):
    queue.enqueue("noop", {}, "sha256:" + "d" * 64, user, max_attempts=2)
    first = queue.claim("w", LEASE)
    retried = queue.fail(first, "w", "boom", backoff_seconds=10)
    assert retried.status == Job.Status.QUEUED and retried.error == "boom"
    assert queue.claim("w", LEASE) is None  # not due yet
    second = queue.claim("w", LEASE, now=later(11))
    assert second.attempts == 2
    final = queue.fail(second, "w", "boom again")
    assert final.status == Job.Status.FAILED and final.finished_at is not None


def test_a_worker_dying_on_the_last_attempt_fails_the_job(user):
    job = queue.enqueue("noop", {}, "sha256:" + "e" * 64, user, max_attempts=1)
    queue.claim("w", LEASE)
    assert queue.claim("other", LEASE, now=later(LEASE + 1)) is None
    job.refresh_from_db()
    assert job.status == Job.Status.FAILED
    assert "final attempt" in job.error


def test_unknown_kind_fails_without_retry(user):
    queue.enqueue("does.not.exist", {}, "sha256:" + "f" * 64, user)
    (job,) = run_pending()
    assert job.status == Job.Status.FAILED and job.attempts == 1
    assert "unknown job kind" in job.error


def test_worker_records_results(user):
    queue.enqueue("noop", {"seconds": 0}, "sha256:" + "1" * 64, user)
    job = Worker(heartbeat=False, standalone=False).run_once()
    assert job.status == Job.Status.SUCCEEDED and job.result == {"slept": 0.0}
