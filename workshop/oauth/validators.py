"""DOT validator with Workshop rules for service identities (SPEC §6, §8)."""

from django.conf import settings
from oauth2_provider.oauth2_validators import OAuth2Validator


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
        return True
