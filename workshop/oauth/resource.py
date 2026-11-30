"""Resource-server side of access tokens, shared by REST (/api) and MCP (/mcp) (SPEC §8).

A token is accepted only if its RS256 signature, issuer, exact audience and expiry
check out, it is still stored (not revoked or rotated away), and its subject is an
active user. Permissions are not decided here: callers check token scopes, then
`workshop.access.policy` checks the subject's current grants.
"""

import hashlib
from dataclasses import dataclass

import jwt
from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import timezone
from oauth2_provider.models import get_access_token_model

from .keys import get_signing_key
from .tokens import ALGORITHM


class InvalidToken(Exception):
    """Missing, malformed, expired, revoked or foreign token (maps to 401)."""


@dataclass(frozen=True)
class TokenClaims:
    user: object
    scopes: frozenset[str]
    client_id: str
    audience: str
    jti: str


def verify_access_token(token: str, audience: str) -> TokenClaims:
    try:
        claims = jwt.decode(
            token,
            get_signing_key().public_key(),
            algorithms=[ALGORITHM],
            audience=audience,
            issuer=settings.OAUTH_ISSUER,
            options={"require": ["exp", "iat", "iss", "aud", "sub", "jti"]},
        )
    except jwt.PyJWTError as exc:
        raise InvalidToken(str(exc)) from exc
    if claims.get("aud") != audience:  # a list of audiences is never accepted
        raise InvalidToken("token audience must be exactly this resource")

    checksum = hashlib.sha256(token.encode("utf-8")).hexdigest()
    stored = get_access_token_model().objects.filter(
        token_checksum=checksum, expires__gt=timezone.now()
    )
    if not stored.exists():
        raise InvalidToken("token is revoked or unknown")

    user = get_user_model().objects.filter(pk=claims["sub"], is_active=True).first()
    if user is None:
        raise InvalidToken("token subject is not an active user")
    return TokenClaims(
        user=user,
        scopes=frozenset(str(claims.get("scope", "")).split()),
        client_id=str(claims.get("client_id", "")),
        audience=audience,
        jti=str(claims["jti"]),
    )
