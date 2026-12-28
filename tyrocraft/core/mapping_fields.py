"""Whether the fields that input mappings read exist, by the schemas of their sources.

A misspelled field is found before the run, not after the steps before it were paid for.
JSON schemas allow fields they don't declare, so an unknown one is an error only where the
schema forbids it, and else a warning.
"""

import re
from difflib import get_close_matches
from typing import Any, Dict, Iterator, List, Optional, Tuple

from .mappings import copied_path, mapping_paths

#: Where the output schema of a node is, by its type
_OUTPUT_SCHEMA_IN = {
    "task": "agent_component",
    "tool": "tool_config",
    "function": "function_config",
}
_STEP = re.compile(r"[^.\[\]]+|\[[^\]]*\]")


def source_schemas(definition: Dict[str, Any], resolver: Any) -> Tuple[Dict[str, Any], List[str]]:
    """The resolved schemas of what mappings read: ``workflow_input`` and the outputs of nodes
    by ID; and why the workflow's own input and output schema can't be resolved. A node's
    is left out then: resolving it is part of running the node, with a message of its own."""
    schemas: Dict[str, Any] = {}
    problems: List[str] = []
    for name in ("workflow_input", "workflow_output"):
        source = (definition.get(name) or {}).get("schema")
        if source is None:
            continue
        try:
            schemas[name] = resolver.resolve_schema(source, node_id=name)
        except Exception as e:  # a missing file, a broken reference, ...
            problems.append(f"The schema of {name} can't be used: {e}")
    schemas.pop("workflow_output", None)
    for node in definition.get("nodes") or []:
        config = node.get(_OUTPUT_SCHEMA_IN.get(node.get("node_type", "task"), "")) or {}
        if source := config.get("output_schema"):
            try:
                schemas[node["node_id"]] = resolver.resolve_schema(source, node_id=node["node_id"])
            except Exception:  # noqa: S112 - see above
                continue
    return schemas, problems


def field_problems(
    definition: Dict[str, Any], schemas: Dict[str, Any]
) -> Tuple[List[str], List[str]]:
    """The fields of ``input_mapping`` that their sources' ``schemas`` (:func:`source_schemas`)
    forbid (errors) or don't declare (warnings). Those that are ``optional`` or have a
    ``default`` may be missing. So may one that a human node
    checks (``auto_reject``), but it is compared too: undeclared, it is hardly ever empty."""
    errors: List[str] = []
    warnings: List[str] = []
    for node in definition.get("nodes") or []:
        for name, mapping in (node.get("input_mapping") or {}).items():
            if mapping.get("optional") or "default" in mapping:
                continue
            for path in dict.fromkeys(mapping_paths(mapping)):
                if found := _undeclared(schemas, path):
                    lacks, forbidden = found
                    (errors if forbidden else warnings).append(
                        f"Node '{node['node_id']}' input mapping '{name}' reads '{path}', but {lacks}"
                    )
        for entry in (node.get("human_config") or {}).get("auto_reject") or []:
            read = read_by(node, entry["if_empty"])
            if read and (found := _undeclared(schemas, read)):
                lacks, forbidden = found
                (errors if forbidden else warnings).append(
                    f"Human node '{node['node_id']}' auto_reject for '{entry['if_empty']}' reads "
                    f"'{read}', but {lacks}"
                )
    return errors, warnings


def declares(schemas: Dict[str, Any], path: str) -> bool:
    """Whether the source's schema has the field at ``path`` for sure, in each alternative."""
    located = _located(path)
    if located is None or located[0] not in schemas:
        return False
    schema = schemas[located[0]]
    current = list(_alternatives(schema, schema))
    for step in located[1]:
        inside = [(option.get("properties") or {}).get(step) for option in current]
        if not all(isinstance(found, dict) for found in inside):
            return False
        current = [option for found in inside for option in _alternatives(found, schema)]
        if not current:  # only null
            return False
    return True


def read_by(node: Dict[str, Any], field: str) -> Optional[str]:
    """The path of a field of the node's mapped input (``request.receipt``) at its source;
    None if the input doesn't pass a value on as it is."""
    name, _, inner = field.partition(".")
    path = copied_path((node.get("input_mapping") or {}).get(name) or {})
    path = path.removeprefix("$.") if path else None
    return f"{path}.{inner}" if path and inner else path


def _located(path: str) -> Optional[Tuple[str, List[str]]]:
    """The source of a path (``workflow_input`` or a node) and the steps to the field in it;
    None if it isn't in a node's output."""
    source, _, rest = path.partition(".")
    if source != "workflow_input":
        output, _, rest = rest.partition(".")
        if output.split("[")[0] != "output":
            return None
    return source, _STEP.findall(rest)


def _undeclared(schemas: Dict[str, Any], path: str) -> Optional[Tuple[str, bool]]:
    """What a source lacks of the path, in words, and whether its schema forbids it; None: it
    has all of it, or can't be told."""
    located = _located(path)
    if located is None or located[0] not in schemas or not located[1]:
        return None
    source, steps = located
    found = _missing(schemas[source], steps)
    if found is None:
        return None
    field, known, forbidden = found
    close = get_close_matches(field, known, n=1, cutoff=0.6)
    hint = f"did you mean '{close[0]}'?" if close else f"it has: {', '.join(sorted(known)[:10])}"
    where = "the workflow's input" if source == "workflow_input" else f"node '{source}'"
    verb = "has" if forbidden else "declares"
    return f"{where} {verb} no field '{field}' ({hint})", forbidden


def _missing(schema: Any, steps: List[str]) -> Optional[Tuple[str, List[str], bool]]:
    """The first field on the way that no alternative of ``schema`` declares, with the declared
    ones and whether it is forbidden; None: all are declared, or can't be told."""
    current = list(_alternatives(schema, schema))
    for step in steps:
        inside: List[Any] = []
        known: List[str] = []
        forbidden = True
        for option in current:
            if step.startswith("[") or step == "*" or step.lstrip("-").isdigit():
                if not isinstance(option.get("items"), dict):
                    return None
                inside.append(option["items"])
                continue
            properties = option.get("properties")
            if isinstance(properties, dict) and step in properties:
                inside.append(properties[step])
            elif not properties or option.get("patternProperties"):
                return None  # says nothing about its fields
            elif isinstance(option.get("additionalProperties"), dict):
                inside.append(option["additionalProperties"])
            else:
                known += properties
                forbidden = forbidden and option.get("additionalProperties") is False
        if not inside:
            return step, known, forbidden
        current = [found for option in inside for found in _alternatives(option, schema)]
    return None


def _alternatives(schema: Any, root: Any, depth: int = 0) -> Iterator[Dict[str, Any]]:
    """The object schemas a value of ``schema`` may have to fit: itself without combinators,
    else each option of its ``anyOf``/``oneOf``; ``allOf`` and what isn't understood say
    nothing (an empty schema)."""
    if not isinstance(schema, dict) or depth > 20 or "allOf" in schema or "if" in schema:
        yield {}
        return
    reference = schema.get("$ref")
    if reference is not None:
        # "#name" is an anchor, which isn't looked up
        target: Any = root if reference == "#" or str(reference).startswith("#/") else None
        for part in str(reference).lstrip("#").split("/")[1:]:
            target = target.get(part) if isinstance(target, dict) else None
        yield from _alternatives(target, root, depth + 1)
        return
    options = schema.get("anyOf") or schema.get("oneOf")
    if not options:
        yield schema
        return
    beside = {k: v for k, v in schema.items() if k not in ("anyOf", "oneOf")}
    for option in options:
        if isinstance(option, dict) and option.get("type") == "null":
            continue
        for found in _alternatives(option, root, depth + 1):
            if found and beside.get("properties"):  # what is declared beside the options holds too
                properties = {**beside["properties"], **(found.get("properties") or {})}
                found = {**beside, **found, "properties": properties}
            yield found
