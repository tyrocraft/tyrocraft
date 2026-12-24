"""Use cases shared by the Studio API, the MCP server and the CLI.

One module per area (``application/<area>.py``) holds plain functions
``op(ctx: AppContext, ...) -> dict``. They raise
:class:`~agent_framework.application.errors.ApplicationError` and never return
HTTP responses; each adapter maps the errors itself (see ADR 0001). What only the use
cases need is beside them: :mod:`.improvement_targets` and :mod:`.workflow_export`.
"""

from .context import AppContext
from .errors import (
    ApplicationError,
    BadRequest,
    Conflict,
    Forbidden,
    Invalid,
    NotFound,
    Unavailable,
)

__all__ = [
    "AppContext",
    "ApplicationError",
    "BadRequest",
    "Conflict",
    "Forbidden",
    "Invalid",
    "NotFound",
    "Unavailable",
]
