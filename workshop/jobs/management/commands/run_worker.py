"""Run a background worker: `manage.py run_worker [--once] [--lease-seconds 60]`."""

import signal

from django.core.management.base import BaseCommand

from workshop.jobs.worker import Worker


class Command(BaseCommand):
    help = "Process background jobs (edition builds, ...) from the PostgreSQL job table."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="process at most one job")
        parser.add_argument("--worker-id", default=None)
        parser.add_argument("--lease-seconds", type=float, default=60)
        parser.add_argument("--poll-seconds", type=float, default=2)

    def handle(self, *args, **options):
        worker = Worker(options["worker_id"], lease_seconds=options["lease_seconds"])
        if options["once"]:
            job = worker.run_once()
            self.stdout.write(f"{job} " if job else "no job\n")
            return
        # SIGTERM/SIGINT: finish the current job, then stop.
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: worker.stopping.set())
        self.stdout.write(f"worker {worker.worker_id} started")
        worker.run_forever(options["poll_seconds"])
        self.stdout.write(f"worker {worker.worker_id} stopped")
