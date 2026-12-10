"""Domain exceptions used across DevForge AI."""
from __future__ import annotations


class DevForgeError(Exception):
    """Base class for all DevForge errors."""

    status_code: int = 500
    code: str = "internal_error"

    def __init__(self, message: str, *, details: dict | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}


class NotFoundError(DevForgeError):
    status_code = 404
    code = "not_found"


class ValidationError(DevForgeError):
    status_code = 422
    code = "validation_error"


class ConflictError(DevForgeError):
    status_code = 409
    code = "conflict"


class SecurityViolation(DevForgeError):
    status_code = 403
    code = "security_violation"


# --- LLM errors ---------------------------------------------------------------
class LLMError(DevForgeError):
    status_code = 502
    code = "llm_error"
    retryable: bool = False

    def __init__(self, message: str, *, provider: str | None = None, details: dict | None = None):
        super().__init__(message, details=details)
        self.provider = provider


class LLMNotConfiguredError(LLMError):
    status_code = 400
    code = "llm_not_configured"


class LLMAuthenticationError(LLMError):
    status_code = 401
    code = "llm_auth_error"


class LLMRateLimitError(LLMError):
    status_code = 429
    code = "llm_rate_limited"
    retryable = True


class LLMTimeoutError(LLMError):
    status_code = 504
    code = "llm_timeout"
    retryable = True


class LLMProviderError(LLMError):
    """Transient provider-side failure (5xx / connection)."""

    retryable = True


class LLMBadRequestError(LLMError):
    status_code = 400
    code = "llm_bad_request"


class LLMResponseFormatError(LLMError):
    """The model answered, but not with valid JSON matching the requested schema."""

    code = "llm_invalid_response"
    retryable = True
