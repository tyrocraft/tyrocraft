"""Rejections without asking: what a human node answers itself (``human_config.auto_reject``).

Each entry names a field that people are shown (``if_empty``), and the ``action`` and
``response`` taken if it is empty, because people always reject then. A random
``check_share`` of these cases still goes to a person, to notice when that is no longer
right. In case of doubt a person is asked: about a field inside something that is no object,
in the random check of a condition's limit, or if the answer doesn't match its schema.

It never approves: the action has to be a rejection (:func:`rejects`), and not the first one.
"""

import logging
from typing import Any, Dict, List, Optional, Set, cast

from .schema_validator import SchemaValidator

logger = logging.getLogger(__name__)

#: Who took the action, as ``timeout`` and ``dry-run``
AUTO_REJECT = "auto-reject"

Record = Dict[str, Any]


def rejects(choice: Record) -> bool:
    """Whether a resolution, or an action of a human node, is a rejection: it has the outcome
    ``fail`` or the ID ``reject``."""
    return choice.get("outcome") == "fail" or choice.get("action", choice.get("id")) == "reject"


def is_empty(shown: Any, field: str) -> bool:
    """Whether a field of what people are shown (``request.receipt``) is empty: missing, null,
    blank, or without content. False if it is inside something that is no object."""
    for name in field.split("."):
        if _blank(shown):
            return True
        if not isinstance(shown, dict):
            return False
        shown = shown.get(name)
    return _blank(shown)


def _blank(value: Any) -> bool:
    if isinstance(value, str):
        return not value.strip()
    return value is None or (isinstance(value, (list, dict)) and not value)


def matching_entry(config: Record, shown: Any) -> Optional[Record]:
    """The first entry of the ``human_config`` whose field is empty in what would be shown."""
    if not isinstance(shown, dict):
        return None
    entries = config.get("auto_reject") or []
    return next((entry for entry in entries if is_empty(shown, entry["if_empty"])), None)


def entry_errors(
    entry: Record, actions: List[Record], inputs: Set[str], names: Set[str]
) -> List[str]:
    """What is wrong with an entry of a human node with these actions and ``input_mapping``
    names, in a workflow with these :func:`declared_names`."""
    errors = []
    field, action_id = str(entry.get("if_empty")), entry.get("action")
    first, *inner = field.split(".")
    # A misspelled field is always empty: it would reject every case
    if first not in inputs:
        errors.append(f"needs '{first}' in the node's input_mapping")
    elif unknown := [name for name in inner if name not in names]:
        errors.append(
            f"names {unknown}, which no inline schema of the workflow has: declare it there, or "
            "map the field to an input of its own"
        )
    position = next((i for i, a in enumerate(actions) if a.get("id") == action_id), None)
    if position is None:
        errors.append(f"action '{action_id}' is not one of the node's actions")
        return errors
    action = actions[position]
    if position == 0 or action.get("approves") or not rejects(action):
        errors.append(
            f"action '{action_id}' has to be a rejection: not the first action, and with the "
            "outcome 'fail' or the ID 'reject'"
        )
    source = action.get("response_schema") or {}
    if source.get("source_type") == "inline":
        errors += answer_errors(entry, source.get("inline") or {})
    return errors


def answer_errors(entry: Record, schema: Optional[Record]) -> List[str]:
    """Why an entry's response isn't one that a person could give (``schema``: resolved)."""
    if schema is None:  # as from a person, a response is ignored then
        return []
    valid, errors = SchemaValidator.validate(cast(Record, entry.get("response")), schema)
    return [] if valid else [f"response doesn't match the action's schema: {'; '.join(errors)}"]


def declared_names(value: Any) -> Set[str]:
    """The names of fields that a workflow itself has: inputs of nodes and properties of
    inline schemas."""
    names: Set[str] = set()
    if isinstance(value, dict):
        for key, inner in value.items():
            if key in ("properties", "input_mapping") and isinstance(inner, dict):
                names |= set(inner)
            names |= declared_names(inner)
    elif isinstance(value, list):
        for inner in value:
            names |= declared_names(inner)
    return names


__all__ = [
    "AUTO_REJECT",
    "answer_errors",
    "declared_names",
    "entry_errors",
    "is_empty",
    "matching_entry",
    "rejects",
]
