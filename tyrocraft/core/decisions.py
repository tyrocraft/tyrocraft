"""The decision log: what people decided on suggestions to improve a workflow.

Each time a person approves or rejects a proposed lesson, accepts or declines a
change of one, or applies or dismisses a recommendation, the store that
holds it gets a :class:`~tyrocraft.core.records.Decision` in the
``workflow_decisions`` collection. It outlives what it was about: a deleted lesson,
a lesson change replaced by the next one, a recommendation that came back.

:func:`acceptance_rates` counts them by what was suggested and by whom. A person
agreeing is not yet a change that helped: for an applied recommendation,
:func:`~tyrocraft.core.recommendations.applied_effect` compares the node
before and after.

:func:`held_back` tells whose suggestions of one kind people keep declining in a workflow:
they are kept, but the Inbox doesn't show them. They get another chance after
:data:`RETRY_DAYS` days without a decision, or when a person asks for it (:func:`show_again`).
"""

import logging
import uuid
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from typing import Any, Deque, Dict, List, Optional, Sequence, Set, Tuple

from pydantic import ValidationError

from .nosql_engine import NoSQLEngine
from .records import Decision

logger = logging.getLogger(__name__)

DECISIONS_COLLECTION = "workflow_decisions"
#: What a decision is about
LESSON, LESSON_CHANGE, RECOMMENDATION = "lesson", "lesson_change", "recommendation"
KINDS = (LESSON, LESSON_CHANGE, RECOMMENDATION)
#: Who proposed it: the rules of :mod:`.recommendations`, a person, or an MCP client
#: (``mcp``, or ``mcp:<name>``)
RULES, PERSON, MCP = "rules", "person", "mcp"
#: When a person last asked to show a source's suggestions of a kind again
SHOWN_AGAIN_COLLECTION = "workflow_sources_shown_again"
#: A source's suggestions of a kind are held back when less than this share of its last
#: decisions, this many, were accepted
HOLD_BACK_BELOW, HOLD_BACK_DECISIONS = 0.10, 10
#: Days after the last decision until they are shown again, and counted afresh
RETRY_DAYS = 30
_EPSILON = 1e-9

#: What was proposed and by whom: ``about``, ``kind`` and ``source`` of a decision
Proposer = Tuple[str, str, str]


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
    """The decisions on every workflow's suggestions or one's, newest first."""
    query = {} if workflow_id is None else {"workflow_id": workflow_id}
    found = []
    for d in store.find(DECISIONS_COLLECTION, query):
        try:
            found.append(
                Decision.model_validate({k: v for k, v in d.items() if not k.startswith("_")})
            )
        except ValidationError as error:  # one broken record doesn't hide the others
            # Not the error's text: it quotes the record, such as lessons and names
            fields = {str(e["loc"][0]) if e["loc"] else "?" for e in error.errors()}
            logger.warning(
                "Decision %s is left out, invalid: %s",
                d.get("decision_id"),
                ", ".join(sorted(fields)),
            )
    return sorted(found, key=lambda d: d.at, reverse=True)


def acceptance_rates(found: Sequence[Decision]) -> List[Dict[str, Any]]:
    """How many of ``found`` were accepted, by ``about``, ``kind`` and ``source``."""
    groups: Dict[Proposer, List[bool]] = defaultdict(list)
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


def held_back(
    store: NoSQLEngine,
    workflow_id: Optional[str] = None,
    last: int = HOLD_BACK_DECISIONS,
    below: float = HOLD_BACK_BELOW,
    now: Optional[datetime] = None,
) -> Dict[str, Set[Proposer]]:
    """Whose suggestions the Inbox doesn't show, by workflow (every one, or one): less than
    ``below`` of the ``last`` decisions on them were accepted. Never those of people.

    Decisions before :func:`show_again`, or before a pause of :data:`RETRY_DAYS` days while
    held back, don't count, nor do those about something the framework no longer suggests.
    """
    query = {} if workflow_id is None else {"workflow_id": workflow_id}
    since = {
        (s["workflow_id"], s["about"], s["kind"], s["source"]): datetime.fromisoformat(s["at"])
        for s in store.find(SHOWN_AGAIN_COLLECTION, query)
    }
    pause = timedelta(days=RETRY_DAYS)
    counted: Dict[Tuple[str, str, str, str], Deque[Tuple[datetime, bool]]] = defaultdict(
        lambda: deque(maxlen=last)
    )

    def held(window: Deque[Tuple[datetime, bool]], at: datetime) -> bool:
        accepted = sum(answer for _, answer in window)
        declined = len(window) == last and accepted < below * last - _EPSILON
        return declined and at - window[-1][0] < pause

    def declined_then_paused(window: Deque[Tuple[datetime, bool]], at: datetime) -> bool:
        return bool(window) and held(window, window[-1][0]) and not held(window, at)

    for decision in reversed(decisions(store, workflow_id)):
        if decision.source == PERSON or decision.about not in KINDS:
            continue
        key = (decision.workflow_id, decision.about, decision.kind, decision.source)
        at = datetime.fromisoformat(decision.at)
        if key in since and at <= since[key]:
            continue
        window = counted[key]
        if declined_then_paused(window, at):
            window.clear()
        window.append((at, decision.accepted))
    found: Dict[str, Set[Proposer]] = defaultdict(set)
    for (workflow, *proposer), window in counted.items():
        if held(window, now or datetime.now(UTC)):
            about, kind, source = proposer
            found[workflow].add((about, kind, source))
    return dict(found)


def show_again(store: NoSQLEngine, workflow_id: str, proposer: Proposer, by: str) -> None:
    """Show the suggestions of a source :func:`held_back` in a workflow again: only decisions
    from now on count."""
    about, kind, source = proposer
    key = {"workflow_id": workflow_id, "about": about, "kind": kind, "source": source}
    asked = {"at": datetime.now(UTC).isoformat(), "by": by}
    with store.transaction():
        if not store.update(SHOWN_AGAIN_COLLECTION, key, asked):
            store.insert(SHOWN_AGAIN_COLLECTION, {**key, **asked})


__all__ = [
    "DECISIONS_COLLECTION",
    "acceptance_rates",
    "decisions",
    "held_back",
    "record_decision",
    "show_again",
    "source_of",
]
