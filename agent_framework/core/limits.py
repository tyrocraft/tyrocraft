"""RunLimits: the time and token limits the engine passes to each run's executor."""

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class RunLimits:
    """The arguments of :class:`WorkflowEngine` with the same names (None: not set)."""

    default_node_timeout_seconds: Optional[int] = None
    timeout_override_seconds: Optional[int] = None
    node_timeout_override_seconds: Optional[int] = None
    default_max_tokens: Optional[int] = None
    max_tokens_override: Optional[int] = None
    default_token_budget: Optional[int] = None
    token_budget_override: Optional[int] = None
