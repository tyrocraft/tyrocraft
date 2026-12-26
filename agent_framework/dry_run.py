"""Run a workflow without a model, to check its control flow.

:class:`DryRunClient` stands in for an OpenAI-compatible client. It answers
every request with :func:`minimal_instance` of the output schema the task node
sends as ``response_format``: the smallest value that satisfies it. The engine
itself runs as usual (validation, data routing, branches, groups, loops,
aggregation), so a dry run shows which nodes run and in which order. Outputs are
placeholders (``"x"``, ``0``, the first enum value), so a branch is chosen by
those values, not by what a model would answer::

    engine = WorkflowEngine(llm_client=DryRunClient(), default_model="dry-run")

Tool nodes answer with placeholders too, unless their server allows calls in dry
runs (``dry_run``, see docs/guide/mcp.md). Task nodes that call tools are not
supported: their requests in the tool-calling loop send no output schema.
"""

import json
import re
from types import SimpleNamespace
from typing import Any, Dict

__all__ = ["DryRunClient", "full_instance", "minimal_instance"]

#: Values tried for string patterns (versions, ids, timestamps, dotted paths)
_PATTERN_CANDIDATES = ["1.0.0", "subtask_1", "2026-01-01T00:00:00Z", "module.function", "x"]


class DryRunClient:
    """A client with ``chat.completions.create`` answering with a minimal valid output."""

    def __init__(self) -> None:
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    @staticmethod
    def _create(**request: Any) -> SimpleNamespace:
        response_format = request.get("response_format") or {}
        schema = response_format.get("json_schema", {}).get("schema")
        if schema is None:
            raise RuntimeError(
                "A dry run needs the node's output schema (response_format) in each request; "
                "nodes that call tools can't be dry-run"
            )
        message = SimpleNamespace(
            content=json.dumps(minimal_instance(schema, schema)), tool_calls=None
        )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message)], usage=SimpleNamespace(total_tokens=0)
        )


def minimal_instance(schema: Any, root: Dict[str, Any]) -> Any:
    """The smallest value satisfying the JSON Schema keywords the bundled workflows use.

    ``root`` is the document that local ``$ref`` s (``#/...``) point into.
    """
    if not isinstance(schema, dict):
        return None
    if "$ref" in schema and schema["$ref"].startswith("#/"):
        target: Any = root
        for part in schema["$ref"][2:].split("/"):
            target = target[part]
        return minimal_instance(target, root)
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    if "allOf" in schema:
        merged: Dict[str, Any] = {}
        for part in schema["allOf"]:
            value = minimal_instance(part, root)
            if isinstance(value, dict):
                merged.update(value)
        return merged
    for key in ("anyOf", "oneOf"):
        if key in schema:
            return minimal_instance(schema[key][0], root)
    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        schema_type = next((t for t in schema_type if t != "null"), "null")
    if schema_type == "object" or (schema_type is None and "properties" in schema):
        properties = schema.get("properties", {})
        value = {
            name: minimal_instance(properties.get(name, {}), root)
            for name in schema.get("required", [])
        }
        for name in properties:  # minProperties: optional properties first, then "field_<n>"
            if len(value) >= schema.get("minProperties", 0):
                break
            value.setdefault(name, minimal_instance(properties[name], root))
        extra = schema.get("additionalProperties")
        while len(value) < schema.get("minProperties", 0):
            value[f"field_{len(value) + 1}"] = (
                minimal_instance(extra, root) if isinstance(extra, dict) else "x"
            )
        return value
    if schema_type == "array":
        item = schema.get("items", {})
        return [minimal_instance(item, root) for _ in range(schema.get("minItems", 0))]
    if schema_type == "string":
        return _string(schema)
    if schema_type in ("integer", "number"):
        return schema.get("minimum", 0)
    if schema_type == "boolean":
        return False
    return None


def full_instance(schema: Any) -> Any:
    """A value with every property of a (resolved) schema, honouring common keywords.

    E.g. a workflow input to start from: input mappings may read optional fields.
    """
    if not isinstance(schema, dict):
        return None
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    for key in ("anyOf", "oneOf"):
        if key in schema:
            return full_instance(schema[key][0])
    if "allOf" in schema:
        merged: Dict[str, Any] = {}
        for part in schema["allOf"]:
            value = full_instance(part)
            if isinstance(value, dict):
                merged.update(value)
        return merged
    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        schema_type = schema_type[0]
    if schema_type == "object" or (schema_type is None and "properties" in schema):
        value = {name: full_instance(sub) for name, sub in schema.get("properties", {}).items()}
        if len(value) < schema.get("minProperties", 0):
            extra = schema.get("additionalProperties")
            value["field_1"] = full_instance(extra) if isinstance(extra, dict) else "x"
        return value
    if schema_type == "array":
        count = max(schema.get("minItems", 0), 1)
        return [full_instance(schema.get("items", {})) for _ in range(count)]
    if schema_type == "string":
        return _string(schema)
    if schema_type in ("integer", "number"):
        return schema.get("minimum", 0)
    if schema_type == "boolean":
        return False
    return None


def _string(schema: Dict[str, Any]) -> str:
    """A short string of at least ``minLength``, matching a ``pattern`` if one is set.

    Pattern candidates: the schema's own string ``examples``, then common shapes.
    """
    min_length: int = schema.get("minLength", 1)
    examples = [e for e in schema.get("examples", []) if isinstance(e, str)]
    for candidate in [*examples, *_PATTERN_CANDIDATES] if "pattern" in schema else []:
        if re.search(schema["pattern"], candidate) and len(candidate) >= min_length:
            return candidate
    return "x" * max(min_length, 1)
