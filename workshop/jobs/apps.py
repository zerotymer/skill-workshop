from django.apps import AppConfig


class JobsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "workshop.jobs"
    label = "jobs"

    def ready(self):
        from . import checks  # noqa: F401  registers the system checks
