"""Background worker loop (SPEC §10 BL-02).

The worker claims one job at a time. While the handler runs, a heartbeat thread
renews the lease every third of its length; if renewal fails the worker has lost
the job to another worker and discards its result. A killed worker simply stops
renewing, so its lease expires and another worker reclaims the job.
"""

import logging
import os
import socket
import threading
import uuid

from django.db import close_old_connections, connection

from . import handlers, queue
from .models import Job

logger = logging.getLogger(__name__)


def default_worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


class _Heartbeat(threading.Thread):
    def __init__(self, job: Job, worker_id: str, lease_seconds: float):
        super().__init__(daemon=True)
        self.job, self.worker_id, self.lease_seconds = job, worker_id, lease_seconds
        self.stop_event = threading.Event()
        self.lost = threading.Event()

    def run(self):
        try:
            while not self.stop_event.wait(self.lease_seconds / 3):
                if not queue.renew(self.job, self.worker_id, self.lease_seconds):
                    self.lost.set()
                    return
        finally:
            connection.close()  # this thread's own connection


class Worker:
    def __init__(
        self,
        worker_id: str | None = None,
        lease_seconds: float = 60,
        heartbeat: bool = True,
        standalone: bool = True,
    ):
        self.worker_id = worker_id or default_worker_id()
        self.lease_seconds = lease_seconds
        self.heartbeat = heartbeat
        # A standalone worker process recycles stale DB connections between jobs;
        # in-process use (tests, one-off calls) must leave the caller's connection alone.
        self.standalone = standalone
        self.stopping = threading.Event()

    def run_once(self, pk: int | None = None) -> Job | None:
        """Claim and run at most one job (only job `pk` if given).

        Returns the job as recorded, or None if nothing was claimed.
        """
        if self.standalone:
            close_old_connections()
        job = queue.claim(self.worker_id, self.lease_seconds, pk=pk)
        if job is None:
            return None
        logger.info("worker %s running %s (attempt %s)", self.worker_id, job, job.attempts)
        beat = _Heartbeat(job, self.worker_id, self.lease_seconds) if self.heartbeat else None
        if beat:
            beat.start()
        try:
            result = handlers.run(job)
            outcome = ("complete", result)
        except handlers.PermanentFailure as exc:
            outcome = ("fail_permanently", str(exc))
        except Exception as exc:  # noqa: BLE001 - every handler error becomes a recorded attempt
            logger.exception("job %s failed", job.pk)
            outcome = ("fail", f"{type(exc).__name__}: {exc}"[:2000])
        finally:
            if beat:
                beat.stop_event.set()
                beat.join()
        if beat and beat.lost.is_set():
            logger.warning(
                "worker %s lost the lease on job %s; result discarded", self.worker_id, job.pk
            )
            return Job.objects.get(pk=job.pk)
        try:
            kind, value = outcome
            if kind == "complete":
                return queue.complete(job, self.worker_id, value)
            return queue.fail(
                job,
                self.worker_id,
                value,
                retry=kind == "fail",
                backoff_seconds=handlers.backoff_seconds(job.kind),
            )
        except queue.LeaseLost:
            logger.warning("worker %s lost job %s before recording it", self.worker_id, job.pk)
            return Job.objects.get(pk=job.pk)

    def run_forever(self, poll_seconds: float = 2.0) -> None:
        while not self.stopping.is_set():
            if self.run_once() is None:
                self.stopping.wait(poll_seconds)


def run_pending(limit: int = 100) -> list[Job]:
    """Process due jobs in-process without heartbeats (tests and one-off commands)."""
    worker = Worker(heartbeat=False, standalone=False)
    done = []
    for _ in range(limit):
        job = worker.run_once()
        if job is None:
            break
        done.append(job)
    return done


def run_inline(job: Job) -> Job:
    """Run one queued job now, in this process (the baseline without a worker).

    Uses the same claim, handler and result recording as a worker, so a job that is
    already running elsewhere or not yet due is left alone.
    """
    worker = Worker(worker_id=f"inline:{default_worker_id()}", heartbeat=False, standalone=False)
    return worker.run_once(pk=job.pk) or Job.objects.get(pk=job.pk)
