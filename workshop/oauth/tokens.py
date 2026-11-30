"""RS256 JWT access tokens bound to exactly one resource (SPEC §8).

DOT calls `jwt_access_token` as its ACCESS_TOKEN_GENERATOR. DOT only settles the
RFC 8707 `resource` when it saves the token, which happens after generation, so
the generator resolves it itself with the validator's own logic.
"""

import time
import uuid

import jwt
from django.conf import settings
from oauthlib.oauth2.rfc6749.errors import CustomOAuth2Error

from .keys import get_signing_key, public_jwk

ALGORITHM = "RS256"


def _invalid_target(request, description: str) -> CustomOAuth2Error:
    return CustomOAuth2Error(error="invalid_target", description=description, request=request)


def _resolve_resource(request) -> str:
    from oauth2_provider.settings import oauth2_settings

    validator = oauth2_settings.OAUTH2_VALIDATOR_CLASS()
    validator._check_and_set_request_resource(request)  # normalizes request.resource to a list
    resources = list(request.resource or [])
    if len(resources) != 1:
        raise _invalid_target(request, "request exactly one resource")
    (resource,) = resources
    if resource not in settings.OAUTH_RESOURCES:
        raise _invalid_target(request, f"unknown resource {resource!r}")
    return resource


def _subject(request) -> str:
    user = getattr(request, "user", None)
    if request.grant_type == "client_credentials" or user is None:
        # A service identity acts as the user registered on its client.
        user = getattr(request.client, "user", None)
    if user is None:
        raise CustomOAuth2Error(
            error="invalid_client", description="client has no service identity", request=request
        )
    return str(user.pk)


def jwt_access_token(request, refresh_token: bool = False) -> str:
    resource = _resolve_resource(request)
    key = get_signing_key()
    now = int(time.time())
    claims = {
        "iss": settings.OAUTH_ISSUER,
        "sub": _subject(request),
        "aud": resource,
        "iat": now,
        "nbf": now,
        "exp": now + int(request.expires_in),
        "jti": uuid.uuid4().hex,
        "client_id": request.client.client_id,
        "scope": " ".join(request.scopes or []),
    }
    headers = {"kid": public_jwk(key)["kid"], "typ": "at+jwt"}
    return jwt.encode(claims, key, algorithm=ALGORITHM, headers=headers)


def exact_audience(request_uri: str, audiences: list[str]) -> bool:
    """DOT resource validator: the token must name exactly this resource."""
    return bool(audiences) and request_uri in audiences
