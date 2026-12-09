"""Shared service-layer exceptions for structured API error handling."""


class ServiceError(Exception):
    """Base exception carrying an error code, message, and HTTP status code."""

    def __init__(self, message: str, code: str = "service_error", status_code: int = 500) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code

    def to_dict(self) -> dict[str, dict[str, str]]:
        return {"error": {"code": self.code, "message": self.message}}


class ConfigurationError(ServiceError):
    """Raised when required server configuration or API credentials are missing."""

    def __init__(self, message: str) -> None:
        super().__init__(message=message, code="configuration_error", status_code=500)


class InvalidInputError(ServiceError):
    """Raised when caller inputs or coordinates are invalid."""

    def __init__(self, message: str, code: str = "invalid_input") -> None:
        super().__init__(message=message, code=code, status_code=400)


class NotFoundError(ServiceError):
    """Raised when a place or route cannot be found."""

    def __init__(self, message: str, code: str = "not_found") -> None:
        super().__init__(message=message, code=code, status_code=404)


class UpstreamAPIError(ServiceError):
    """Raised when an external API request fails, times out, or returns invalid data."""

    def __init__(
        self,
        message: str,
        code: str = "upstream_api_error",
        status_code: int = 502,
    ) -> None:
        super().__init__(message=message, code=code, status_code=status_code)
