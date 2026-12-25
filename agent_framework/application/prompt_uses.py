"""Where a system prompt is used, so that a recommended one can replace it everywhere.

A recommendation to change a prompt keeps the hash of the prompt it ``replaces``. The nodes
that still have it are looked up when the recommendation is shown, in the newest version of
each workflow: those changed since then are no longer listed.
"""

import re
from typing import TYPE_CHECKING, Any, Dict, Iterable, Iterator, List, Optional, Tuple

from ..core.assets import content_hash
from ..core.schema_resolver import SchemaResolver
from .models import PromptUse, Recommendation
from .workflow_export import _name

if TYPE_CHECKING:
    from .context import AppContext

Record = Dict[str, Any]


class PromptUses:
    """The system prompts of the project's workflows, as they are now. Prebuilt workflows
    can't be changed, so they only count for their own recommendations."""

    def __init__(self, ctx: "AppContext") -> None:
        assets = ctx.catalog()
        self._prompts = ctx.prompt_loader(assets)
        self._resolver = SchemaResolver(ctx.schema_loader(assets), self._prompts)
        self._newest: Dict[str, Record] = {}
        for entry in ctx.workflow_files().values():
            if entry["error"] is None:
                known = self._newest.get(entry["definition"]["workflow_id"])
                if known is None or _version(entry) > _version(known):
                    self._newest[entry["definition"]["workflow_id"]] = entry

    def add_to(self, workflow_id: str, recommendations: Iterable[Recommendation]) -> None:
        """Set the ``uses`` of those that replace a prompt."""
        for recommendation in recommendations:
            if recommendation.replaces and recommendation.node_id:
                recommendation.uses = self._find(
                    recommendation.replaces, workflow_id, recommendation.node_id
                )

    def hash_of(
        self, workflow_id: str, node_id: str, definition: Optional[Record] = None
    ) -> Optional[str]:
        """The hash of a node's system prompt in ``definition`` (default: the workflow's
        newest version); None if it has none or its file is missing."""
        component = self._component(workflow_id, node_id, definition)
        return self._hash(component.get("system_prompt"))

    def _find(self, replaced: str, workflow_id: str, node_id: str) -> List[PromptUse]:
        schema = self._schema(self._component(workflow_id, node_id))
        found = []
        for name, entry in sorted(self._newest.items()):
            if entry.get("prebuilt") and name != workflow_id:
                continue
            for node, component in _components(entry["definition"]):
                source = component.get("system_prompt")
                if self._hash(source) == replaced:
                    found.append(
                        PromptUse(
                            workflow_id=name,
                            node_id=node,
                            file=entry["file"],
                            prompt_file=self._file(component["system_prompt"]),
                            same_schema=self._schema(component) == schema,
                        )
                    )
        return found

    def _component(
        self, workflow_id: str, node_id: str, definition: Optional[Record] = None
    ) -> Record:
        if definition is None:
            definition = (self._newest.get(workflow_id) or {}).get("definition") or {}
        return dict(_components(definition)).get(node_id, {})

    def _hash(self, source: Any) -> Optional[str]:
        if not isinstance(source, dict):
            return None
        try:
            return content_hash(self._resolver.resolve_prompt(source))
        except Exception:  # a missing file, or a definition that isn't valid
            return None

    def _schema(self, component: Record) -> Any:
        try:
            return self._resolver.resolve_schema(component["output_schema"])
        except Exception:  # as for a prompt
            return None

    def _file(self, source: Record) -> Optional[str]:
        if source.get("source_type", "inline") == "inline":
            return None
        name = _name("prompt", source)
        asset = self._prompts.assets.resolve("prompt", name)
        return asset.path if asset else name


def _components(definition: Record) -> Iterator[Tuple[str, Record]]:
    """The ``agent_component`` of each task node, with the node's ID."""
    nodes = definition.get("nodes")
    for node in nodes if isinstance(nodes, list) else []:
        if isinstance(node, dict) and isinstance(node.get("agent_component"), dict):
            yield str(node.get("node_id")), node["agent_component"]


def _version(entry: Record) -> List[int]:
    return [int(part) for part in re.findall(r"\d+", str(entry["definition"].get("version")))]
