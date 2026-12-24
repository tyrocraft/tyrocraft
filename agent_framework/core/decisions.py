"""The decision log: what people decided on proposals to improve a workflow.

Each time a person approves or rejects a proposed lesson, accepts or declines a
suggested change of one, or applies or dismisses a recommendation, the store that
holds it gets a :class:`~agent_framework.core.records.Decision` in the
``workflow_decisions`` collection. It outlives what it was about: a deleted lesson,
a suggestion replaced by the next one, a recommendation that came back.

:func:`acceptance_rates` counts them by what was proposed and by whom. A person
agreeing is not yet a change that helped: for an applied recommendation,
:func:`~agent_framework.core.recommendations.applied_effect` compares the node
before and after.
"""

import uuid
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .nosql_engine import NoSQLEngine
from .records import Decision

DECISIONS_COLLECTION = "workflow_decisions"
#: What a decision is about
LESSON, SUGGESTION, RECOMMENDATION = "lesson", "suggestion", "recommendation"
#: Who proposed it: the rules of :mod:`.recommendations`, a person, or an MCP client
#: (``mcp``, or ``mcp:<name>``)
RULES, PERSON, MCP = "rules", "person", "mcp"


def source_of(proposed_by: Optional[str]) -> str:
    """The source a decision counts for: people are not told apart, MCP clients are."""
    name = proposed_by or ""
    return name if name == MCP or name.startswith(f"{MCP}:") else PERSON


def record_decision(
    store: NoSQLEngine,
    about: str,
    kind: str,
    source: str,
    accepted: bool,
    by: Optional[str],
    workflow_id: str,
    node_id: Optional[str],
    item_id: str,
    **details: Any,
) -> None:
    """Add a decision to the log; ``details``: ``lesson``, ``text``, ``reason``, ``value``,
    ``at`` (default: now)."""
    store.insert(
        DECISIONS_COLLECTION,
        {
            "decision_id": uuid.uuid4().hex,
            "at": datetime.now(UTC).isoformat(),
            "about": about,
            "kind": kind,
            "source": source,
            "accepted": accepted,
            "by": by,
            "workflow_id": workflow_id,
            "node_id": node_id,
            "item_id": item_id,
            **{key: value for key, value in details.items() if value is not None},
        },
    )


def decisions(store: NoSQLEngine, workflow_id: Optional[str] = None) -> List[Decision]:
    """The decisions on every workflow's proposals or one's, newest first."""
    query = {} if workflow_id is None else {"workflow_id": workflow_id}
    found = [
        Decision.model_validate({k: v for k, v in d.items() if not k.startswith("_")})
        for d in store.find(DECISIONS_COLLECTION, query)
    ]
    return sorted(found, key=lambda d: d.at, reverse=True)


def acceptance_rates(found: Sequence[Decision]) -> List[Dict[str, Any]]:
    """How many of ``found`` were accepted, by ``about``, ``kind`` and ``source``."""
    groups: Dict[Tuple[str, str, str], List[bool]] = defaultdict(list)
    for decision in found:
        groups[decision.about, decision.kind, decision.source].append(decision.accepted)
    return [
        {
            "about": about,
            "kind": kind,
            "source": source,
            "decisions": len(answers),
            "accepted": sum(answers),
            "rate": sum(answers) / len(answers),
        }
        for (about, kind, source), answers in sorted(groups.items())
    ]


__all__ = [
    "DECISIONS_COLLECTION",
    "acceptance_rates",
    "decisions",
    "record_decision",
    "source_of",
]
