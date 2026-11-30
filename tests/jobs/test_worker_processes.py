"""BL-02 acceptance with real worker processes (SPEC §10).

A worker is killed with SIGKILL in the middle of a job; after its lease expires a
second worker takes the job over and finishes it, and one terminal result is
recorded. (That builds never move release pointers is covered in
tests/editions/test_build_jobs.py.)
"""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from workshop.jobs import queue
from workshop.jobs.models import Job

pytestmark = pytest.mark.django_db(transaction=True)

ROOT = Path(__file__).resolve().parents[2]
LEASE = 2  # seconds
JOB_SECONDS = 4


def start_worker(worker_id: str) -> subprocess.Popen:
    from django.db import connection

    db = connection.settings_dict
    env = {
        **os.environ,
        "DJANGO_DEBUG": "true",
        "POSTGRES_DB": db["NAME"],
        "POSTGRES_HOST": db["HOST"] or "localhost",
        "POSTGRES_PORT": str(db["PORT"] or 5432),
    }
    return subprocess.Popen(
        [
            sys.executable,
            "manage.py",
            "run_worker",
            "--worker-id",
            worker_id,
            "--lease-seconds",
            str(LEASE),
            "--poll-seconds",
            "0.2",
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )


def wait_until(predicate, timeout: float, what: str):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {what}")


def current(job_id: int) -> Job:
    return Job.objects.get(pk=job_id)


def test_killed_worker_job_is_reclaimed_after_lease_expiry(make_user, workspace):
    user = make_user("ops")
    job = queue.enqueue("noop", {"seconds": JOB_SECONDS}, "sha256:" + "9" * 64, user)
    workers = []
    try:
        first = start_worker("worker-a")
        workers.append(first)
        wait_until(lambda: current(job.pk).lease_owner == "worker-a", 30, "worker-a to claim")
        time.sleep(LEASE)  # worker-a renews its lease while it works
        assert current(job.pk).status == Job.Status.RUNNING
        assert current(job.pk).lease_owner == "worker-a"

        first.send_signal(signal.SIGKILL)  # dies mid-job: no result, no more renewals
        first.wait(timeout=10)
        killed_at = time.monotonic()

        second = start_worker("worker-b")
        workers.append(second)
        done = wait_until(
            lambda: (j := current(job.pk)).status == Job.Status.SUCCEEDED and j,
            60,
            "worker-b to finish the job",
        )
        # worker-b could only take over once worker-a's lease had expired.
        assert time.monotonic() - killed_at >= LEASE - 0.5
        assert done.attempts == 2
        assert done.result == {"slept": float(JOB_SECONDS)}
        assert done.lease_owner == "" and done.finished_at is not None
        assert Job.objects.filter(status=Job.Status.SUCCEEDED).count() == 1
    finally:
        for worker in workers:
            if worker.poll() is None:
                worker.send_signal(signal.SIGTERM)  # graceful stop after the current job
                try:
                    worker.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    worker.kill()


def test_sigterm_finishes_the_current_job_then_stops(make_user):
    user = make_user("ops")
    job = queue.enqueue("noop", {"seconds": 1}, "sha256:" + "8" * 64, user)
    worker = start_worker("worker-c")
    try:
        wait_until(lambda: current(job.pk).lease_owner == "worker-c", 30, "worker-c to claim")
        worker.send_signal(signal.SIGTERM)
        assert worker.wait(timeout=30) == 0
        assert current(job.pk).status == Job.Status.SUCCEEDED
    finally:
        if worker.poll() is None:
            worker.kill()


def test_heartbeats_keep_a_long_job_with_its_worker(make_user):
    """A job longer than the lease stays with one live worker while another one polls."""
    user = make_user("ops")
    workers = [start_worker("worker-d"), start_worker("worker-e")]
    try:
        job = queue.enqueue("noop", {"seconds": JOB_SECONDS}, "sha256:" + "7" * 64, user)
        done = wait_until(
            lambda: (j := current(job.pk)).status == Job.Status.SUCCEEDED and j,
            60,
            "the job to finish",
        )
        assert done.attempts == 1  # never reclaimed: the lease was renewed throughout
    finally:
        for worker in workers:
            worker.send_signal(signal.SIGTERM)
            try:
                worker.wait(timeout=15)
            except subprocess.TimeoutExpired:
                worker.kill()
