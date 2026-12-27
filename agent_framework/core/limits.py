"""RunLimits: the time and token limits of a :class:`WorkflowEngine`'s runs."""

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class RunLimits:
    """Limits of an engine's runs, for ``WorkflowEngine(limits=...)`` (None: not set).

    A ``default_...`` applies where the workflow sets none, an ``..._override`` whatever it sets.
    The timeout of workflows that set none is the engine's ``default_timeout_seconds``.

    Args:
        default_node_timeout_seconds: Time limit per attempt of task nodes that have none
            (``timeout`` or an inherited constraint; default: no limit)
        timeout_override_seconds: Timeout of every workflow (``execute(timeout_seconds=...)``
            still wins)
        node_timeout_override_seconds: Time limit per attempt of every task node
        default_max_tokens: ``max_tokens`` of task nodes that end up with none (default: not
            sent, the server decides)
        max_tokens_override: ``max_tokens`` of every task node; lowered to the model's output
            limit if the model registry or the server gives one
        default_token_budget: Token budget of runs whose workflow sets no integer
            ``inherited_constraints.token_budget`` (default: no limit)
        token_budget_override: Token budget of every run; a child run has its own
    """

    default_node_timeout_seconds: Optional[int] = None
    timeout_override_seconds: Optional[int] = None
    node_timeout_override_seconds: Optional[int] = None
    default_max_tokens: Optional[int] = None
    max_tokens_override: Optional[int] = None
    default_token_budget: Optional[int] = None
    token_budget_override: Optional[int] = None
