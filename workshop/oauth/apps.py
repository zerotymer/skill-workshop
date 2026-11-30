from django.apps import AppConfig, apps
from django.db.models.signals import post_migrate


def _ensure_public_client(**kwargs):
    from .clients import ensure_public_client

    ensure_public_client()


class OauthConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "workshop.oauth"
    label = "oauth"

    def ready(self):
        # Every `migrate` (and every test database) ends with the default client in place.
        # post_migrate is only sent for apps with models, so listen on the app owning the table.
        post_migrate.connect(
            _ensure_public_client,
            sender=apps.get_app_config("oauth2_provider"),
            dispatch_uid="public-client",
        )
