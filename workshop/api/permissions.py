"""Token scope checks for /api (SPEC §8). Object permissions come later, from the policy."""

from rest_framework.exceptions import APIException, NotAuthenticated
from rest_framework.permissions import SAFE_METHODS, BasePermission

READ = "skills:read"


class InsufficientScope(APIException):
    status_code = 403
    default_code = "insufficient_scope"

    def __init__(self, scope: str):
        super().__init__(f"this request needs the {scope!r} scope")
        self.scope = scope


class TokenScope(BasePermission):
    """Views declare `required_scope`; reads default to skills:read.

    Anonymous callers may only read (public content); writes need a token.
    """

    def has_permission(self, request, view):
        scope = getattr(view, "required_scope", READ)
        if request.auth is None:
            if request.method in SAFE_METHODS:
                return True
            raise NotAuthenticated()
        if scope not in request.auth.scopes:
            raise InsufficientScope(scope)
        return True
