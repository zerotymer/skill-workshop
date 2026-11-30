"""DOT validator with Workshop rules for service identities and the default client."""

from django.conf import settings
from oauth2_provider.oauth2_validators import OAuth2Validator

from .clients import is_public_client


class WorkshopOAuth2Validator(OAuth2Validator):
    def validate_scopes(self, client_id, scopes, client, request, *args, **kwargs):
        """Service identities (client credentials) can never approve or publish."""
        if not super().validate_scopes(client_id, scopes, client, request, *args, **kwargs):
            return False
        if (
            client is not None
            and client.authorization_grant_type == client.GRANT_CLIENT_CREDENTIALS
        ):
            return not set(scopes) & set(settings.SERVICE_FORBIDDEN_SCOPES)
        if is_public_client(client):
            # Anyone can use the default client, so it only gets the scopes it needs.
            return set(scopes) <= set(settings.PUBLIC_CLIENT_SCOPES)
        return True
