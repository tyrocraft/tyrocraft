"""Where a system prompt is used, so that a recommended one can replace it everywhere.

A recommendation to change a prompt keeps the hash of the prompt it ``replaces``. The nodes
that still have it are looked up when the recommendation is shown, in the newest version of
each workflow: those changed since then are no longer listed. In the asset store,
:meth:`PromptUses.replace` makes them all refer to one stored prompt.
"""

import copy
import json
import re
from typing import TYPE_CHECKING, Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from ..core.assets import (
    Asset,
    AssetCatalog,
    AssetError,
    bundled_assets,
    check_path,
    content_hash,
    references,
)
from ..core.schema_resolver import SchemaResolver
from .errors import BadRequest, Conflict, Invalid
from .models import PromptUse, Recommendation
from .workflow_export import _name
from .workflows import validator

if TYPE_CHECKING:
    from .context import AppContext

Record = Dict[str, Any]


class PromptUses:
    """The system prompts of the project's workflows, as they are now. Prebuilt workflows
    can't be changed, so they only count for their own recommendations."""

    def __init__(self, ctx: "AppContext") -> None:
        self._ctx = ctx
        self._stored = assets = ctx.catalog()
        self._prompts = ctx.prompt_loader(assets)
        self._resolver = SchemaResolver(ctx.schema_loader(assets), self._prompts)
        self._newest: Dict[str, Record] = {}
        for entry in ctx.workflow_files().values():
            if entry["error"] is None:
                known = self._newest.get(entry["definition"]["workflow_id"])
                if known is None or _version(entry) > _version(known):
                    self._newest[entry["definition"]["workflow_id"]] = entry

    def add_to(self, workflow_id: str, recommendations: Iterable[Recommendation]) -> None:
        """Set the ``uses`` of those that replace a prompt, and ``save_as`` if
        :meth:`replace` can change them."""
        for recommendation in recommendations:
            if recommendation.replaces and recommendation.node_id:
                recommendation.uses = self._find(
                    recommendation.replaces, workflow_id, recommendation.node_id
                )
                if self._stored and recommendation.system_prompt and recommendation.uses:
                    recommendation.save_as = self._save_as(
                        self._stored, workflow_id, recommendation.node_id, recommendation.uses
                    )

    def replace(
        self, prompt: str, prompt_file: str, uses: Sequence[PromptUse], overwrite: bool, author: str
    ) -> Tuple[Asset, List[str]]:
        """Save ``prompt`` in the store as ``prompt_file`` and make the nodes ``uses`` refer to
        it: a new revision, with the next version, of each workflow that didn't yet. Everything
        is checked before the first write. Returns the prompt and the changed workflow files.

        Raises:
            BadRequest: The assets are files, or the prompt can't be saved at that path
            Conflict: Another prompt is there (``used_by``: the workflow files that refer to it)
                and not ``overwrite``, or a workflow pins the version of one to change
            Invalid: A workflow to change isn't valid
        """
        stored = self._stored
        if stored is None:
            raise BadRequest("Only prompts and workflows in the asset store can be changed at once")
        source = {"source_type": "file", "file_path": prompt_file}
        self._check_file(stored, source, prompt, overwrite)
        changed: Dict[str, Record] = {}
        for use in uses:
            if use.prompt_file != prompt_file:
                entry = self._newest[use.workflow_id]
                definition = changed.setdefault(use.file, copy.deepcopy(entry["definition"]))
                dict(_components(definition))[use.node_id]["system_prompt"] = dict(source)
        checker = validator(self._ctx)
        for file, definition in changed.items():
            self._check_pins(stored, file, definition)
            definition["version"] = _next_version(definition.get("version"))
            valid, errors = checker.validate(definition)
            if not valid:
                raise Invalid(f"'{file}' is not a valid workflow: leave its nodes out", errors)
        saved = stored.save("prompt", prompt_file, prompt, author)
        for file, definition in changed.items():
            content = json.dumps(definition, indent=2, ensure_ascii=False)
            stored.save("workflow", file, content, author)
        return saved, list(changed)

    @staticmethod
    def _check_file(stored: AssetCatalog, source: Record, prompt: str, overwrite: bool) -> None:
        path, name = source["file_path"], _name("prompt", source)
        try:
            check_path("prompt", path)
            bundled = bundled_assets().get("prompt", path)
        except AssetError as error:
            raise BadRequest(str(error)) from None
        found = stored.resolve("prompt", name)
        if "/" not in path or (found and found.path != path):
            why = f"'{found.path}' hides it" if found else "it needs a folder"
            raise BadRequest(f"Can't use '{path}': {why}. Choose a path like answer/system.md")
        if bundled and not stored.backend.get("prompt", path):  # would change prebuilt workflows
            raise BadRequest(f"'{path}' is a prompt of the package: choose another path")
        if found and found.content != prompt and not overwrite:
            used_by = [
                workflow.path
                for workflow in stored.backend.list("workflow")
                if ("prompt", name) in references("workflow", workflow.path, workflow.content)
            ]
            raise Conflict(
                f"There is another prompt at '{path}'. Changing it changes every workflow that "
                "refers to it",
                details={"used_by": used_by},
            )

    @staticmethod
    def _check_pins(stored: AssetCatalog, file: str, definition: Record) -> None:
        """Refuse to change the version of a workflow that a workflow node pins."""
        for parent in stored.backend.list("workflow"):
            try:
                nodes = parent.json().get("nodes")
            except (ValueError, AttributeError):  # not a workflow
                continue
            for node in nodes if isinstance(nodes, list) else []:
                config = node.get("workflow_config") if isinstance(node, dict) else None
                if (
                    isinstance(config, dict)
                    and config.get("workflow") == file
                    and config.get("version") is not None
                ):
                    raise Conflict(
                        f"'{parent.path}' pins version {config['version']} of '{file}': "
                        "remove the pin first, or leave its nodes out"
                    )

    @staticmethod
    def _save_as(
        stored: AssetCatalog, workflow_id: str, node_id: str, uses: Sequence[PromptUse]
    ) -> str:
        """The prompt file all uses share, if it is the project's own, else a new one."""
        files = {use.prompt_file for use in uses}
        [shared] = files if len(files) == 1 else [None]
        if shared and all(u.same_schema for u in uses) and stored.backend.get("prompt", shared):
            return shared
        path = f"{node_id}/system.md"
        return path if stored.resolve("prompt", path[:-3]) is None else f"{workflow_id}/{path}"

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


def _next_version(version: Any) -> Any:
    """1.0.1 after 1.0.0; other versions stay, as in the Studio's Edit."""
    match = re.fullmatch(r"(\d+\.\d+\.)(\d+)", str(version))
    return f"{match[1]}{int(match[2]) + 1}" if match else version


def _version(entry: Record) -> List[int]:
    return [int(part) for part in re.findall(r"\d+", str(entry["definition"].get("version")))]
