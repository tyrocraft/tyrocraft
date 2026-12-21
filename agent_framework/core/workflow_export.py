"""Self-contained workflow definitions: schema and prompt references replaced by their content.

A definition's task nodes and workflow input/output usually name schema and
prompt **files** (``source_type`` ``file``, ``reference`` or ``component``),
which live in your schema and prompt directories (or the store) or in the
package. :func:`inline_references` replaces each with an ``inline`` source of
the content the engine would load, so the definition validates and runs
without those files.
"""

import copy
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional

from .prompt_loader import DEFAULT_PROMPT_DIRECTORY, PromptLoader
from .schema_loader import DEFAULT_SCHEMA_DIRECTORY, SchemaLoader
from .schema_resolver import SchemaResolver

__all__ = ["UnresolvedReferences", "inline_references"]

_BUNDLED = {DEFAULT_SCHEMA_DIRECTORY.resolve(), DEFAULT_PROMPT_DIRECTORY.resolve()}


class UnresolvedReferences(ValueError):
    """References that resolve to nothing; ``missing`` has ``where: name (why)`` for each."""

    def __init__(self, missing: List[str]):
        super().__init__(f"{len(missing)} reference(s) can't be resolved: {'; '.join(missing)}")
        self.missing = missing


def _name(kind: str, source: Dict[str, Any]) -> str:
    """The asset name a source refers to, as the loaders look it up."""
    if source.get("source_type") == "component":
        return f"{source.get('component') or source.get('component_name')}/system"
    target = str(source.get("file_path") or source.get("reference") or "")
    if kind == "schema":
        return target.split("#", 1)[0]
    path = PurePosixPath(target)  # a prompt file: component/type.md, or component.md
    return f"{path.parent}/{path.stem}" if str(path.parent) != "." else f"{path.stem}/system"


def inline_references(
    definition: Dict[str, Any],
    schema_loader: Optional[SchemaLoader] = None,
    prompt_loader: Optional[PromptLoader] = None,
) -> Dict[str, Any]:
    """A copy of a definition with every schema and prompt reference inlined.

    Inlined: the ``workflow_input`` and ``workflow_output`` schemas, each node's
    ``agent_component`` ``input_schema``, ``output_schema``, ``system_prompt``
    and ``correction_prompt``, its human actions' ``response_schema`` and its
    ``function_config.output_schema``. Each
    is resolved with :class:`SchemaResolver`, as the engine does: the first of
    your directories (or the store) that has it wins over the bundled files, and
    ``$ref`` inside a schema, into other files too, are replaced. What was
    inlined is listed under ``metadata.exported``: ``exported_at`` and
    ``inlined`` (``where``, ``kind``, the ``reference`` as written, the ``file``
    it came from and its ``origin``, ``yours`` or ``bundled``). The definition
    itself is left as it is.

    Args:
        definition: A workflow definition
        schema_loader: Loads schemas (default: the bundled ones only)
        prompt_loader: Loads prompts (default: the bundled ones only)
    Returns:
        The self-contained definition
    Raises:
        UnresolvedReferences: Some reference resolves to nothing (nothing is returned)
    """
    schema_loader = schema_loader or SchemaLoader()
    prompt_loader = prompt_loader or PromptLoader()
    resolver = SchemaResolver(schema_loader, prompt_loader)
    result = copy.deepcopy(definition)
    inlined: List[Dict[str, str]] = []
    missing: List[str] = []

    def inline(owner: Any, key: str, where: str, kind: str) -> None:
        source = owner.get(key) if isinstance(owner, dict) else None
        if not isinstance(source, dict) or source.get("source_type", "inline") == "inline":
            return
        name = _name(kind, source)
        reference = str(source.get("file_path") or source.get("reference") or name)
        try:
            if kind == "schema":
                content: Any = resolver.resolve_schema(source, where)
            else:
                content = resolver.resolve_prompt(source, where)
        except Exception as e:
            cause = getattr(e, "original_error", None) or e
            missing.append(f"{where}: {reference} ({cause})")
            return
        loader = schema_loader if kind == "schema" else prompt_loader
        asset = loader.assets.resolve(kind, name)
        origin = (
            "bundled"
            if asset and asset.source != "store" and Path(asset.source).resolve() in _BUNDLED
            else "yours"
        )
        owner[key] = {"source_type": "inline", "inline": content}
        entry = {"where": where, "kind": kind, "reference": reference}
        inlined.append({**entry, "file": asset.path if asset else name, "origin": origin})

    for part in ("workflow_input", "workflow_output"):
        inline(result.get(part), "schema", f"{part}.schema", "schema")
    nodes = result.get("nodes")
    for node in nodes if isinstance(nodes, list) else []:
        if not isinstance(node, dict):
            continue
        node_id = node.get("node_id")
        component = node.get("agent_component")
        for key in ("input_schema", "output_schema", "system_prompt", "correction_prompt"):
            kind = "prompt" if key.endswith("prompt") else "schema"
            inline(component, key, f"{node_id}.agent_component.{key}", kind)
        actions = (node.get("human_config") or {}).get("actions")
        for i, action in enumerate(actions if isinstance(actions, list) else []):
            where = f"{node_id}.human_config.actions[{i}].response_schema"
            inline(action, "response_schema", where, "schema")
        function_config = node.get("function_config")
        inline(
            function_config, "output_schema", f"{node_id}.function_config.output_schema", "schema"
        )
    if missing:
        raise UnresolvedReferences(missing)
    metadata = result.setdefault("metadata", {})
    if isinstance(metadata, dict):
        metadata["exported"] = {
            "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "inlined": inlined,
        }
    return result
