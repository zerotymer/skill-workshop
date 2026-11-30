"""System checks: features that only a separate worker can run (SPEC §10 BL-02)."""

from django.conf import settings
from django.core.checks import Warning, register

NEEDS_WORKER = {
    "EVALUATION_ENABLED": "runtime evaluations",
    "HOOK_OUTBOUND_ENABLED": "outbound hook deliveries",
}


@register()
def worker_required(app_configs, **kwargs):
    if settings.WORKER_ENABLED:
        return []
    return [
        Warning(
            f"{name} is on but WORKER_ENABLED is off: {what} are queued and never run.",
            hint="Run `manage.py run_worker` and set WORKER_ENABLED=true.",
            id="jobs.W001",
        )
        for name, what in NEEDS_WORKER.items()
        if getattr(settings, name, False)
    ]
