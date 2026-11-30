"""Job kinds. A handler gets the claimed job and returns a JSON-able result.

Raise `PermanentFailure` for errors a retry cannot fix (e.g. the pinned input no
longer matches); any other exception is retried until `max_attempts`.
"""

import time
from collections.abc import Callable

from .models import Job


class PermanentFailure(Exception):
    pass


HANDLERS: dict[str, Callable[[Job], dict]] = {}
# Seconds to wait before retry n is `backoff * n`; a callable is read at retry time.
BACKOFF: dict[str, float | Callable[[], float]] = {}
DEFAULT_BACKOFF_SECONDS = 5.0
NOOP_MAX_SECONDS = 300


def handler(kind: str, *, backoff: float | Callable[[], float] | None = None):
    def register(function: Callable[[Job], dict]):
        HANDLERS[kind] = function
        if backoff is not None:
            BACKOFF[kind] = backoff
        return function

    return register


def backoff_seconds(kind: str) -> float:
    value = BACKOFF.get(kind, DEFAULT_BACKOFF_SECONDS)
    return float(value() if callable(value) else value)


@handler("noop")
def noop(job: Job) -> dict:
    """Diagnostics: wait `seconds` (capped) and succeed. Used to check workers and leases."""
    seconds = max(0.0, min(float(job.payload.get("seconds", 0)), NOOP_MAX_SECONDS))
    time.sleep(seconds)
    return {"slept": seconds}


@handler("edition.build")
def edition_build(job: Job) -> dict:
    from workshop.editions.services import run_build_job

    return run_build_job(job)


def _hook_backoff() -> float:
    from django.conf import settings

    return settings.HOOK_DELIVERY_BACKOFF_SECONDS


@handler("hook.deliver", backoff=_hook_backoff)
def hook_deliver(job: Job) -> dict:
    from workshop.hooks.delivery import deliver

    return deliver(job)


@handler("evaluation.run")
def evaluation_run(job: Job) -> dict:
    from workshop.evaluations.services import run_job

    return run_job(job)


def run(job: Job) -> dict:
    function = HANDLERS.get(job.kind)
    if function is None:
        raise PermanentFailure(f"unknown job kind {job.kind!r}")
    return function(job)
