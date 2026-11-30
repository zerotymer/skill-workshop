"""OAuth discovery documents and JWKS (RFC 8414, RFC 9728, RFC 7517). No authentication."""

import json

from django.conf import settings
from django.http import Http404, JsonResponse
from django.views.decorators.http import require_GET
from oauth2_provider import views as oauth2_views

from .keys import get_signing_key, public_jwk

_RESOURCES = {"api": "API_RESOURCE", "mcp": "MCP_RESOURCE"}


def _json(body: dict) -> JsonResponse:
    response = JsonResponse(body)
    response["Cache-Control"] = "public, max-age=300"
    response["Access-Control-Allow-Origin"] = "*"
    return response


def _url(path: str) -> str:
    return f"{settings.WORKSHOP_ORIGIN}{path}"


@require_GET
def authorization_server_metadata(request):
    return _json(
        {
            "issuer": settings.OAUTH_ISSUER,
            "authorization_endpoint": _url("/o/authorize/"),
            "token_endpoint": _url("/o/token/"),
            "revocation_endpoint": _url("/o/revoke_token/"),
            "jwks_uri": _url("/o/jwks.json"),
            "scopes_supported": sorted(settings.OAUTH_SCOPES),
            "response_types_supported": ["code"],
            "response_modes_supported": ["query"],
            "grant_types_supported": ["authorization_code", "refresh_token", "client_credentials"],
            "token_endpoint_auth_methods_supported": [
                "none",
                "client_secret_basic",
                "client_secret_post",
            ],
            "code_challenge_methods_supported": ["S256"],
            "authorization_response_iss_parameter_supported": True,
        }
    )


@require_GET
def protected_resource_metadata(request, resource: str):
    setting = _RESOURCES.get(resource)
    if setting is None:
        raise Http404
    return _json(
        {
            "resource": getattr(settings, setting),
            "authorization_servers": [settings.OAUTH_ISSUER],
            "scopes_supported": sorted(settings.OAUTH_SCOPES),
            "bearer_methods_supported": ["header"],
            "resource_signing_alg_values_supported": ["RS256"],
        }
    )


@require_GET
def jwks(request):
    return _json({"keys": [public_jwk(get_signing_key())]})


def resource_metadata_url(resource: str) -> str:
    return _url(f"/.well-known/oauth-protected-resource/{resource}")


class TokenView(oauth2_views.TokenView):
    """DOT's token endpoint, with JSON errors labelled as JSON (RFC 6749 §5.2).

    Errors raised while the token is created (e.g. `invalid_target` for a resource
    that does not match the grant) come back with a JSON body but an HTML content
    type from DOT 3.4.
    """

    def post(self, request, *args, **kwargs):
        response = super().post(request, *args, **kwargs)
        if response.status_code >= 400 and not response.get("Content-Type", "").startswith(
            "application/json"
        ):
            try:
                json.loads(response.content)
            except ValueError:
                return response
            response["Content-Type"] = "application/json"
            response["Cache-Control"] = "no-store"
        return response
