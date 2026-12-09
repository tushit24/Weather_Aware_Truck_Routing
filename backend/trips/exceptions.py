"""Custom DRF exception handler for structured ServiceError responses."""

from rest_framework.response import Response
from rest_framework.views import exception_handler

from .services.errors import ServiceError


def custom_exception_handler(exc: Exception, context: dict):
    """Return structured JSON for ServiceError instances, delegating others to DRF."""
    if isinstance(exc, ServiceError):
        return Response(exc.to_dict(), status=exc.status_code)
    return exception_handler(exc, context)
