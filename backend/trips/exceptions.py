"""Custom DRF exception handler for structured ServiceError and throttle responses."""

import math

from rest_framework.exceptions import Throttled
from rest_framework.response import Response
from rest_framework.views import exception_handler

from .services.errors import ServiceError


def custom_exception_handler(exc: Exception, context: dict):
    """Return structured JSON for ServiceError and Throttled, delegating others to DRF."""
    if isinstance(exc, ServiceError):
        return Response(exc.to_dict(), status=exc.status_code)

    response = exception_handler(exc, context)
    if isinstance(exc, Throttled) and response is not None:
        wait_seconds = math.ceil(exc.wait) if exc.wait is not None else None
        wait_hint = (
            f" Please wait {wait_seconds} seconds before retrying."
            if wait_seconds
            else " Please wait a moment before retrying."
        )
        response.data = {
            "error": {
                "code": "rate_limit_exceeded",
                "message": f"Too many requests.{wait_hint}",
            }
        }
    return response
