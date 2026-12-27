"""The models, tools and workflows a run may choose from, and the schemas and data that name them.

A workflow refers to what is available in two ways:

- **Schemas**: ``"x-available"`` on a field whose value is an ID says it must be one
  of the available models' ``model_id``, tools' ``tool_id`` or workflows' ``workflow`` (their
  file): ``"x-available": "models"`` (or ``"tools"``, ``"workflows"``), or with a filter, ``{"source": "models",
  "capabilities": ["function_calling"]}``. Every key but ``source`` filters the
  records: a list must be contained in the record's list, any other value must
  equal the record's. The engine turns the marker into an ``enum`` of those IDs
  (:func:`apply_available`), so a node that names another fails validation and is
  retried with a correction. How many may be chosen follows from the schema around
  the marker: on a string one, on an array's items (or a property of them) several,
  within ``minItems`` / ``maxItems`` / ``uniqueItems``.
- **Data**: an ``input_mapping`` source ``available.<kind>``, e.g. ``available.models``,
  gives the full records (capabilities, context window, ...), e.g. for a prompt.

The engine determines the lists once, when a run that uses either starts
(:func:`uses_available`), and keeps them with the run: a resumed run gets the same
lists. Models: those of the model registry, then those the LLM client's base URL
serves, else the default model alone with assumed details (:func:`available_models`).
Tools: every tool of the engine's MCP servers (:func:`available_tools`). Workflows: the
engine's ``builder_workflows`` (:mod:`~agent_framework.core.builder_workflows`). A run that
uses the models fails at its start if there are none; an empty tool list is allowed
(a workflow may branch on it, as the workflow builder skips its tool selector).
"""

import copy
import logging
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Set

from .mappings import mapping_paths
from .mcp_tools import MCPConfigError, MCPServerConfig, MCPToolManager, ToolConnectionError
from .model_discovery import (
    ModelDiscoveryError,
    assumed_model,
    client_endpoint,
    discover_models,
    merge_models,
)
from .model_registry import ModelRegistry
from .workflow_exceptions import WorkflowError

logger = logging.getLogger(__name__)

__all__ = [
    "AVAILABLE_KINDS",
    "MARKER",
    "MAX_TOOLS",
    "Available",
    "apply_available",
    "available_ids",
    "available_models",
    "available_tools",
    "field_types",
    "markers",
    "uses_available",
]

#: The schema keyword that restricts a value to the available IDs
MARKER = "x-available"
#: What can be available: the key of each kind's IDs
AVAILABLE_KINDS = {"models": "model_id", "tools": "tool_id", "workflows": "workflow"}
#: The most tools a run may choose from
MAX_TOOLS = 100

#: The available records by kind (``{"models": [...], "tools": [...], "workflows": [...]}``)
Available = Dict[str, List[Dict[str, Any]]]

#: Where a node or the workflow names a schema
_SCHEMA_KEYS = ("input_schema", "output_schema", "response_schema", "schema")


def available_models(
    llm_client: Any,
    model_registry_path: Optional[str] = None,
    default_model: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """The models to choose from, in the ModelRecommender ``available_models`` format:
    the model registry's, then those the client's base URL serves (at most 50), else
    the ``default_model`` alone with assumed capabilities (no tool calling)."""
    endpoint = client_endpoint(llm_client)
    discovered: List[Dict[str, Any]] = []
    if endpoint:
        try:
            discovered = discover_models(*endpoint)
        except ModelDiscoveryError as e:
            logger.info("No models discovered: %s", e)
    registered: List[Dict[str, Any]] = []
    if model_registry_path:
        with ModelRegistry(db_path=model_registry_path) as registry:
            registered = registry.list_models_for_recommender()
    models = merge_models(registered, discovered)
    if not models and default_model:
        models = [assumed_model(default_model)]
    return models


def available_tools(
    mcp_servers: Optional[Mapping[str, MCPServerConfig]], schemas: bool = False
) -> List[Dict[str, Any]]:
    """Every tool of the MCP servers, as tool selector candidates (none without servers);
    not those of servers configured with ``builder: false``, nor what is switched off.
    ``schemas``: with the ``input_schema`` of each, for whoever writes a tool node.

    Raises:
        WorkflowError: If a server cannot be reached or there are more than MAX_TOOLS
    """
    offered = {name: c for name, c in (mcp_servers or {}).items() if c.builder and not c.disabled}
    if not offered:
        return []
    tools: List[Dict[str, Any]] = []
    try:
        with MCPToolManager(offered) as manager:
            for server in sorted(offered):
                for spec in manager.list_tools(server):
                    properties = (spec.input_schema or {}).get("properties") or {}
                    tools.append(
                        {
                            "tool_id": f"{spec.server}/{spec.name}",
                            "server": spec.server,
                            "tool": spec.name,
                            "description": spec.description or spec.name,
                            "parameters": sorted(properties),
                            "required_parameters": sorted(
                                (spec.input_schema or {}).get("required") or []
                            ),
                            "output_fields": field_types(spec.output_schema),
                            "side_effects": spec.side_effects,
                            **({"input_schema": spec.input_schema} if schemas else {}),
                        }
                    )
    except (MCPConfigError, ToolConnectionError) as e:
        raise WorkflowError(f"Cannot discover the MCP tools: {e}") from e
    if len(tools) > MAX_TOOLS:
        raise WorkflowError(
            f"The MCP servers offer {len(tools)} tools; a run takes at most {MAX_TOOLS}. "
            "Configure fewer servers."
        )
    return tools


def field_types(schema: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """The JSON type of each field an object schema declares ("any": not a single one)."""
    types = {
        name: field.get("type") if isinstance(field, dict) else None
        for name, field in ((schema or {}).get("properties") or {}).items()
    }
    return {name: t if isinstance(t, str) else "any" for name, t in types.items()}


def _spec(marker: Any) -> Dict[str, Any]:
    """A marker as ``{"source": kind, **filters}``.

    Raises:
        ValueError: For a marker that names no known kind
    """
    spec = {"source": marker} if isinstance(marker, str) else marker
    if not isinstance(spec, dict) or spec.get("source") not in AVAILABLE_KINDS:
        raise ValueError(
            f"{MARKER} must be one of {sorted(AVAILABLE_KINDS)} or an object with such a "
            f"'source', not {marker!r}"
        )
    return spec


def available_ids(marker: Any, available: Available) -> List[str]:
    """The IDs a marker allows: those of its kind's records that pass its filters."""
    spec = _spec(marker)
    kind = spec["source"]
    filters = {key: value for key, value in spec.items() if key != "source"}

    def passes(record: Dict[str, Any]) -> bool:
        for key, wanted in filters.items():
            have = record.get(key)
            if isinstance(wanted, list):
                if not isinstance(have, list) or not set(wanted) <= set(have):
                    return False
            elif have != wanted:
                return False
        return True

    id_key = AVAILABLE_KINDS[kind]
    return [record[id_key] for record in available.get(kind) or [] if passes(record)]


def markers(schema: Any) -> Iterator[Any]:
    """Every ``x-available`` marker in a schema, at any depth."""
    if isinstance(schema, dict):
        if MARKER in schema:
            yield schema[MARKER]
        for value in schema.values():
            yield from markers(value)
    elif isinstance(schema, list):
        for item in schema:
            yield from markers(item)


def apply_available(schema: Dict[str, Any], available: Optional[Available]) -> Dict[str, Any]:
    """The schema with each ``x-available`` marker's field restricted to its IDs.

    The marker stays (the studio reads it); an ``enum`` next to it is narrowed to the
    IDs it shares with them. An optional field with no ID to choose from is left out:
    model servers may refuse an empty ``enum``. Without ``available`` (a run that determined nothing)
    the schema is returned as it is.
    """
    if available is None or not any(True for _ in markers(schema)):
        return schema

    def apply(node: Any) -> Any:
        if isinstance(node, dict):
            result = {key: apply(value) for key, value in node.items()}
            if MARKER in node:
                ids = available_ids(node[MARKER], available)
                if isinstance(node.get("enum"), list):
                    ids = [i for i in ids if i in node["enum"]]
                result["enum"] = ids
            fields = node.get("properties")
            if isinstance(fields, dict):
                result["properties"] = {
                    name: field
                    for name, field in result["properties"].items()
                    if name in (node.get("required") or [])
                    or not (isinstance(fields[name], dict) and MARKER in fields[name])
                    or field["enum"]
                }
            return result
        if isinstance(node, list):
            return [apply(item) for item in node]
        return node

    return apply(copy.deepcopy(schema))  # type: ignore[no-any-return]


def _schema_sources(definition: Any) -> Iterator[Dict[str, Any]]:
    """Every schema source (``{"source_type": ...}``) in a workflow definition."""
    if isinstance(definition, dict):
        for key, value in definition.items():
            if key in _SCHEMA_KEYS and isinstance(value, dict) and "source_type" in value:
                yield value
            else:
                yield from _schema_sources(value)
    elif isinstance(definition, list):
        for item in definition:
            yield from _schema_sources(item)


def _mapped_sources(definition: Any) -> Iterator[str]:
    """Every path an ``input_mapping`` reads (``from``, ``${...}``) in a workflow definition."""
    if isinstance(definition, dict):
        for key, value in definition.items():
            if key == "input_mapping" and isinstance(value, dict):
                for entry in value.values():
                    if isinstance(entry, dict):
                        yield from mapping_paths(entry)
            else:
                yield from _mapped_sources(value)
    elif isinstance(definition, list):
        for item in definition:
            yield from _mapped_sources(item)


def _condition_strings(definition: Any) -> Iterator[str]:
    """Every condition and switch field of a workflow definition's containers."""
    if isinstance(definition, dict):
        for key, value in definition.items():
            if key in ("condition", "switch_field") and isinstance(value, str):
                yield value
            else:
                yield from _condition_strings(value)
    elif isinstance(definition, list):
        for item in definition:
            yield from _condition_strings(item)


def uses_available(
    definition: Dict[str, Any], resolve: Callable[[Dict[str, Any]], Dict[str, Any]]
) -> Set[str]:
    """The kinds (``models``, ``tools``, ``workflows``) a workflow uses: in an ``x-available``
    marker of a schema it names (resolved with ``resolve``; one that can't be is
    skipped, validation reports it), an ``input_mapping`` source, a condition or a
    switch field (``available.<kind>``)."""
    kinds: Set[str] = set()
    for source in _schema_sources(definition):
        try:
            schema = resolve(source)
        except Exception:  # noqa: BLE001 - reported where the schema is used
            continue
        for marker in markers(schema):
            kinds.add(_spec(marker)["source"])
    paths = [*_mapped_sources(definition), *_condition_strings(definition)]
    for kind in AVAILABLE_KINDS:
        if any(f"available.{kind}" in path for path in paths):
            kinds.add(kind)
    return kinds
