"""Map service and policy exceptions to REST responses with OAuth challenges (SPEC §6, §8)."""

from rest_framework import status
from rest_framework.exceptions import AuthenticationFailed, NotAuthenticated
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_handler

from workshop.access.policy import Forbidden, NotVisible
from workshop.evaluations import services as evaluation_services
from workshop.hooks import observations
from workshop.skills import services

from .auth import challenge
from .permissions import InsufficientScope


def _unauthenticated(detail: str) -> Response:
    response = Response({"detail": detail}, status=status.HTTP_401_UNAUTHORIZED)
    response["WWW-Authenticate"] = challenge()
    return response


def exception_handler(exc, context):
    request = context.get("request")
    anonymous = request is None or request.auth is None
    if isinstance(exc, NotVisible):
        # Anonymous callers cannot tell a private resource from a missing one.
        if anonymous:
            return _unauthenticated("authentication required")
        return Response({"detail": "not found"}, status=status.HTTP_404_NOT_FOUND)
    if isinstance(exc, Forbidden):
        return Response({"detail": str(exc) or "forbidden"}, status=status.HTTP_403_FORBIDDEN)
    if isinstance(exc, services.PublishConflict):
        return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
    if isinstance(exc, services.PackageInvalid):
        return Response({"errors": exc.errors}, status=status.HTTP_400_BAD_REQUEST)
    if isinstance(exc, observations.InboundDisabled):
        return Response(
            {"detail": "agent events are not enabled"}, status=status.HTTP_404_NOT_FOUND
        )
    if isinstance(exc, observations.ObservationInvalid):
        return Response({"errors": exc.errors}, status=status.HTTP_400_BAD_REQUEST)
    if isinstance(exc, observations.ObservationConflict):
        return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
    if isinstance(exc, evaluation_services.EvaluationInvalid):
        return Response({"errors": exc.errors}, status=status.HTTP_400_BAD_REQUEST)
    if isinstance(exc, services.NotPublishable):
        return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

    response = drf_handler(exc, context)
    if response is None:
        return None
    if isinstance(exc, InsufficientScope):
        response["WWW-Authenticate"] = challenge(error="insufficient_scope", scope=exc.scope)
    elif isinstance(exc, AuthenticationFailed):
        response["WWW-Authenticate"] = challenge(error="invalid_token")
    elif isinstance(exc, NotAuthenticated):
        response["WWW-Authenticate"] = challenge()
    return response
