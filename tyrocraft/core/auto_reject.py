"""Rejections without asking: what a human node answers itself (``human_config.auto_reject``).

Each entry names a field that people are shown (``if_empty``), and the ``action`` and
``response`` taken if it is empty, because people always reject then. A random
``check_share`` of these cases still goes to a person, to notice when that is no longer
right.

In case of doubt a person is asked. A field that is there and blank is empty, but a missing
one only if the schema of its source has it there for sure: it may be misspelled, or have
moved. Nor is it empty if a step before gave nothing at all, since that step may have failed.

It never approves: the action has to be a rejection (:func:`rejects`), and not the first one.
"""

from typing import Any, Callable, Dict, List, Optional, cast

from .mapping_fields import declares, read_by
from .schema_validator import SchemaValidator

#: Who took the action, as ``timeout`` and ``dry-run``
AUTO_REJECT = "auto-reject"

Record = Dict[str, Any]


def rejects(choice: Record) -> bool:
    """Whether a resolution, or an action of a human node, is a rejection: it has the outcome
    ``fail`` or the ID ``reject``."""
    return choice.get("outcome") == "fail" or choice.get("action", choice.get("id")) == "reject"


def is_empty(shown: Any, field: str, node: Record, schemas: Dict[str, Any]) -> bool:
    """Whether a field of what people are shown at the node (``request.receipt``) is empty for
    sure: null, blank or without content; or missing, although ``schemas``
    (:func:`~tyrocraft.core.mapping_fields.source_schemas`) have it there. Without schemas,
    a missing field is never empty."""
    if not isinstance(shown, dict):
        return False
    path = read_by(node, field)
    declared = path is not None and declares(schemas, path)
    first, *inner = field.split(".")
    entry = (node.get("input_mapping") or {}).get(first) or {}
    given = shown.get(first)
    if given is None or given == {} or ("default" in entry and given == entry["default"]):
        # Nothing came from the source. A step may have failed and been skipped, so only the
        # workflow's input says that there is nothing
        from_input = path is not None and path.split(".")[0] == "workflow_input"
        if not from_input or not declared:
            return False
    value: Any = shown
    for name in (first, *inner):
        if isinstance(value, dict) and name in value:
            value = value[name]
        elif value is None or isinstance(value, dict):
            return declared
        else:
            return False  # not the object it should be
    return _blank(value)


def _blank(value: Any) -> bool:
    if isinstance(value, str):
        return not value.strip()
    return value is None or (isinstance(value, (list, dict)) and not value)


def matching_entry(node: Record, shown: Any, schemas: Dict[str, Any]) -> Optional[Record]:
    """The first ``auto_reject`` entry of a human node whose field is empty in what would be
    shown."""
    entries = (node.get("human_config") or {}).get("auto_reject") or []
    return next((e for e in entries if is_empty(shown, e["if_empty"], node, schemas)), None)


def entry_errors(node: Record, entry: Record) -> List[str]:
    """What is wrong with an entry of a human node, without the schemas in files."""

    def inline(action: Record) -> Optional[Record]:
        source = action.get("response_schema") or {}
        return (source.get("inline") or {}) if source.get("source_type") == "inline" else None

    first = str(entry.get("if_empty")).split(".")[0]
    errors = []
    if first not in (node.get("input_mapping") or {}):
        errors.append(f"needs '{first}' in the node's input_mapping")
    actions = (node.get("human_config") or {}).get("actions") or []
    return errors + answer_errors(entry, actions, inline)


def answer_errors(
    entry: Record, actions: List[Record], schema_of: Callable[[Record], Optional[Record]]
) -> List[str]:
    """Why an entry's answer can't be given without asking: not one of the actions, no
    rejection, or no response that a person could give. (``schema_of`` None: any)"""
    name = entry.get("action")
    position = next((i for i, action in enumerate(actions) if action.get("id") == name), None)
    if position is None:
        return [f"action '{name}' is not one of the node's actions"]
    action = actions[position]
    if position == 0 or action.get("approves") or not rejects(action):
        return [
            f"action '{name}' has to be a rejection: not the first action, and with the "
            "outcome 'fail' or the ID 'reject'"
        ]
    schema = schema_of(action)
    if schema is None:  # as from a person, a response is ignored then
        return []
    valid, errors = SchemaValidator.validate(cast(Record, entry.get("response")), schema)
    return [] if valid else [f"response doesn't match the action's schema: {'; '.join(errors)}"]


__all__ = [
    "AUTO_REJECT",
    "answer_errors",
    "entry_errors",
    "is_empty",
    "matching_entry",
    "rejects",
]
