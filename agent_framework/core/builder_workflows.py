"""The workflows that the workflow builder may use as steps (#499).

``WorkflowEngine(builder_workflows=[...])`` names their files, a project does so in its
setting ``builder_workflows``. When the builder starts, each becomes a record of the run's
``available.workflows`` (see :mod:`~agent_framework.core.availability`):

- ``workflow``, ``workflow_id``, ``name``, ``description``, ``version``
- ``input_schema`` and ``output_schema``, with their references resolved
- ``config``: the ``workflow_config`` of a node that runs it, pinned to its schemas
- ``needs_model``: whether it has a task node
- ``asks_people``: whether it has a human node
- ``side_effects``: the tools with side effects that it can call
- ``calls``: its workflow ID and those of the workflows it runs

The last four count the workflows it runs, at any depth. A tool that the run's available
tools don't list counts as one with side effects.

A workflow whose output schema declares no fields can't be offered: nothing could tell
whether it fits a step.
"""

import json
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Set, Tuple

from .schema_resolver import SchemaResolver
from .subworkflows import pinned_config, task_node_paths
from .workflow_exceptions import WorkflowError

__all__ = [
    "MAX_BUILDER_WORKFLOWS",
    "adopt_schemas",
    "check_offer",
    "has_tools",
    "workflow_problems",
    "workflow_record",
]

#: The most workflows a run may choose from, unless the engine sets another limit
MAX_BUILDER_WORKFLOWS = 100

Record = Dict[str, Any]
#: Gives the definition of the workflow that a ``workflow_config`` names
Load = Callable[[Record], Record]


def _definitions(definition: Record, load: Load) -> Iterator[Record]:
    """A valid workflow and those it runs, at any depth."""
    yield definition
    for node in definition["nodes"]:
        if node.get("workflow_config"):
            yield from _definitions(load(node["workflow_config"]), load)


def _tools(definitions: Iterable[Record]) -> Set[str]:
    """The IDs of the tools that nodes call or their models can call."""
    return {
        f"{tool['server']}/{tool['tool']}"
        for definition in definitions
        for node in definition["nodes"]
        for tool in [
            *([node["tool_config"]] if node.get("tool_config") else []),
            *((node.get("agent_component") or {}).get("tools") or []),
        ]
    }


def has_tools(definition: Record, load: Load) -> bool:
    """Whether a valid workflow, or one it runs, can call tools."""
    return bool(_tools(_definitions(definition, load)))


def _schemas(definition: Record, resolver: SchemaResolver) -> Tuple[Record, Record]:
    schemas = resolver.resolve_workflow_schemas(definition)
    return schemas.get("input_schema") or {}, schemas.get("output_schema") or {}


def check_offer(definition: Record, resolver: SchemaResolver) -> None:
    """Check that a valid workflow says enough to be offered.

    Raises:
        WorkflowError: Its output schema declares no fields, or a schema can't be loaded
    """
    _, output = _schemas(definition, resolver)
    if not output.get("properties"):
        raise WorkflowError(
            "its output schema declares no fields, so nothing can tell whether it fits a step"
        )


def workflow_record(
    file: str,
    definition: Record,
    load: Load,
    resolver: SchemaResolver,
    tools: Optional[List[Record]] = None,
) -> Record:
    """The record of a valid workflow (see the module docstring); ``tools``: the run's
    available tools."""
    harmless = {tool["tool_id"] for tool in tools or [] if not tool.get("side_effects")}
    definitions = list(_definitions(definition, load))
    input_schema, output_schema = _schemas(definition, resolver)
    return {
        "workflow": file,
        "workflow_id": definition["workflow_id"],
        "name": definition.get("workflow_name") or definition["workflow_id"],
        "description": definition.get("description") or "",
        "version": definition["version"],
        "input_schema": input_schema,
        "output_schema": output_schema,
        "config": pinned_config(file, definition, resolver),
        "needs_model": bool(task_node_paths(definition, load)),
        "asks_people": any(
            node.get("node_type") == "human" for d in definitions for node in d["nodes"]
        ),
        "side_effects": sorted(_tools(definitions) - harmless),
        "calls": sorted({d["workflow_id"] for d in definitions}),
    }


def _types(schema: Any) -> Set[str]:
    kind = schema.get("type") if isinstance(schema, dict) else None
    return set(kind) if isinstance(kind, list) else {kind} if kind else set()


def _conflicts(given: Any, wanted: Any, path: str) -> Iterator[str]:
    """Why data of the ``given`` schema can't be what ``wanted`` describes, as far as the types
    and fields they declare tell."""
    have, want = _types(given), _types(wanted)
    if have and want and not (have | ({"number"} if "integer" in have else set())) & want:
        yield f"'{path}' is {' or '.join(sorted(have))}, not {' or '.join(sorted(want))}"
        return
    if not isinstance(given, dict) or not isinstance(wanted, dict):
        return
    if isinstance(given.get("items"), dict) and isinstance(wanted.get("items"), dict):
        yield from _conflicts(given["items"], wanted["items"], f"{path}[]")
        return
    declared = given.get("properties") or {}
    for name, field in (wanted.get("properties") or {}).items():
        if name in declared:
            yield from _conflicts(declared[name], field, f"{path}.{name}")
        elif declared and name in (wanted.get("required") or []):
            yield f"'{path}' has no field '{name}'"


def workflow_problems(subtask: Record, record: Optional[Record]) -> Iterator[str]:
    """Everything in a subtask's contracts that doesn't fit a run of the workflow."""
    if record is None:
        yield "the workflow is not available"
        return
    contract = subtask.get("input_contract") or {}
    sources = contract.get("sources") or {}
    inputs = record["input_schema"].get("properties") or {}
    if unknown := sorted(set(sources) - set(inputs)):
        yield f"it has no input fields {unknown}"
    given = {name for name, source in sources.items() if not source.get("optional")}
    if missing := sorted(set(record["input_schema"].get("required") or []) - given):
        yield f"nothing in the workflow always gives its input fields {missing}"
    fields = (contract.get("schema") or {}).get("properties") or {}
    for name in sources:
        for problem in _conflicts(fields.get(name), inputs.get(name), name):
            yield f"its input doesn't fit: {problem}"
    wanted = (subtask.get("output_contract") or {}).get("schema") or {}
    output = record["output_schema"]
    for name, field in (wanted.get("properties") or {}).items():
        if name not in output["properties"]:
            yield f"it doesn't declare the output field '{name}'"
            continue
        if name in (wanted.get("required") or []) and name not in (output.get("required") or []):
            yield f"its output may lack the field '{name}'"
        for problem in _conflicts(output["properties"][name], field, name):
            yield f"its output doesn't fit: {problem}"


def adopt_schemas(subtask: Record, record: Record) -> None:
    """Give a subtask that fits the workflow the workflow's own schemas, which are what the
    steps around it and the built workflow's input and output must agree with."""
    if '"$ref"' in json.dumps([record["input_schema"], record["output_schema"]]):
        return  # a recursive schema: its parts mean nothing on their own
    contract = subtask.get("input_contract") or {}
    if sources := contract.get("sources"):
        inputs = record["input_schema"]
        contract["schema"] = {
            "type": "object",
            "properties": {name: inputs["properties"][name] for name in sources},
            "required": [name for name in inputs.get("required") or [] if name in sources],
        }
    subtask["output_contract"] = {
        **(subtask.get("output_contract") or {}),
        "schema": record["output_schema"],
    }
