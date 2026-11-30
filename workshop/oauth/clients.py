"""The default public OAuth client (references/ARCHITECTURE.md §6).

Any active account can complete the authorization-code + PKCE flow with this
client from a native MCP or CLI client and receive a token. The client is public
(no secret), redirects only to loopback addresses, shows a consent screen, and
may request only `settings.PUBLIC_CLIENT_SCOPES`. Tokens carry the signed-in
user's own permissions, checked on every request.
"""

from django.conf import settings
from oauth2_provider.models import get_application_model

NAME = "Skill Workshop (MCP and CLI)"


def ensure_public_client():
    """Create or update the default client from settings. Safe to call repeatedly."""
    model = get_application_model()
    fields = {
        "name": NAME,
        "client_type": model.CLIENT_PUBLIC,
        "authorization_grant_type": model.GRANT_AUTHORIZATION_CODE,
        "redirect_uris": " ".join(settings.PUBLIC_CLIENT_REDIRECT_URIS),
        "skip_authorization": False,
        "algorithm": model.NO_ALGORITHM,
    }
    application = model.objects.filter(client_id=settings.PUBLIC_CLIENT_ID).first()
    if application is None:
        return model.objects.create(client_id=settings.PUBLIC_CLIENT_ID, **fields)
    changed = [name for name, value in fields.items() if getattr(application, name) != value]
    for name in changed:
        setattr(application, name, fields[name])
    if changed:
        application.save(update_fields=changed)
    return application


def is_public_client(client) -> bool:
    return client is not None and client.client_id == settings.PUBLIC_CLIENT_ID
