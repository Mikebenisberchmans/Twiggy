"""Domain errors. Every error carries a stable machine-readable `code`.

REST maps them to HTTP status codes; the MCP layer maps them to tool errors whose text is a
JSON object ``{"error": {"code", "message", "details"}}`` so an agent can branch on `code`.
"""

from __future__ import annotations

from typing import Any


class DomainError(Exception):
    status_code = 400
    default_code = "BAD_REQUEST"

    def __init__(
        self, message: str, *, code: str | None = None, details: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code or self.default_code
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {"error": {"code": self.code, "message": self.message, "details": self.details}}


class Unauthorized(DomainError):
    status_code = 401
    default_code = "UNAUTHORIZED"


class Forbidden(DomainError):
    status_code = 403
    default_code = "FORBIDDEN"


class NotFound(DomainError):
    status_code = 404
    default_code = "NOT_FOUND"


class Conflict(DomainError):
    status_code = 409
    default_code = "CONFLICT"


class ValidationFailed(DomainError):
    status_code = 422
    default_code = "VALIDATION_FAILED"


class GuardrailViolation(DomainError):
    """A safety rule (allergen, diet, budget, confirmation) refused the action."""

    status_code = 422
    default_code = "GUARDRAIL_VIOLATION"


class RateLimited(DomainError):
    status_code = 429
    default_code = "RATE_LIMITED"
