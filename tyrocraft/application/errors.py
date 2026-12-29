"""Typed errors of the use cases; adapters map them to their own responses."""

from typing import Any, Dict, List, Optional, Union


class ApplicationError(Exception):
    """A use case can't be carried out.

    Args:
        message: What went wrong, for the person who asked
        errors: The individual problems (e.g. validation errors, or per field), if any
        details: More fields for the response body (e.g. a schedule's ``check``), if any
    """

    def __init__(
        self,
        message: str,
        errors: Optional[Union[List[str], Dict[str, str]]] = None,
        details: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(message)
        self.message, self.errors, self.details = message, errors, details


class BadRequest(ApplicationError):
    """The request is malformed or not allowed as sent."""


class NotFound(ApplicationError):
    """What the request names doesn't exist."""


class Conflict(ApplicationError):
    """The request conflicts with the current state."""


class Invalid(ApplicationError):
    """The request is well-formed but its content is invalid."""


class Unavailable(ApplicationError):
    """A needed resource isn't configured, e.g. no model or LLM client."""


class Forbidden(ApplicationError):
    """What the request names exists but can't be accessed, e.g. a folder without permission."""


class Unauthorized(ApplicationError):
    """Nobody is logged in, or their token isn't valid (any more)."""
