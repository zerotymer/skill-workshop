"""Bearer JWT authentication for /api. Tokens in the query string are never read."""

from django.conf import settings
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed

from workshop.oauth.resource import InvalidToken, verify_access_token
from workshop.oauth.views import resource_metadata_url


def challenge(**params: str) -> str:
    parts = [f'resource_metadata="{resource_metadata_url("api")}"']
    parts += [f'{key}="{value}"' for key, value in params.items()]
    return "Bearer " + ", ".join(parts)


class BearerJWTAuthentication(BaseAuthentication):
    def authenticate(self, request):
        header = get_authorization_header(request).split()
        if not header:
            return None
        if header[0].lower() != b"bearer" or len(header) != 2:
            raise AuthenticationFailed("use 'Authorization: Bearer <token>'")
        try:
            claims = verify_access_token(header[1].decode("ascii"), settings.API_RESOURCE)
        except (InvalidToken, UnicodeDecodeError) as exc:
            raise AuthenticationFailed(str(exc)) from exc
        return claims.user, claims

    def authenticate_header(self, request):
        return challenge()
