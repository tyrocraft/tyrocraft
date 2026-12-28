"""Workflow nodes: a node that runs another workflow (#256).

A ``workflow`` node names a workflow file in ``workflow_config.workflow``:
``prebuilt:<file>`` for one of the package's prebuilt workflows, else a file of
the engine's workflows (``WorkflowEngine(workflows_dir=...)``, or its asset
catalog's workflows). ``workflow_config.version`` pins its version;
``input_schema_hash`` and ``output_schema_hash`` pin its schemas instead, so that
another version runs as long as they are the same (:func:`check_pins`).

The node's mapped input is the child workflow's input, and the child's output
is the node's output. The child is its own run, recorded with
``parent_run_id`` and ``parent_node_id``; the node's execution record has its
``child_run_id``. Its run ID derives from the parent run and the node's path,
so a parent run resumed by a worker resumes the child run too. If the node is
retried, or a new run resumes a failed parent run
(:mod:`~tyrocraft.core.checkpoints`), a new child run resumes the failed one, if
that got the same input (:mod:`~tyrocraft.core.resume`).
"""

import json
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from .assets import AssetCatalog, content_hash
from .schema_resolver import SchemaResolver
from .workflow_exceptions import WorkflowError

#: The package's prebuilt workflow definitions (the studio lists them as ``prebuilt:<file>``)
PREBUILT_WORKFLOWS_DIR = Path(__file__).resolve().parent.parent / "workflows"
#: The prefix of a prebuilt workflow's file name
PREBUILT_PREFIX = "prebuilt:"

#: The schema that each hash in a ``workflow_config`` is of
_PINNED_SCHEMAS = {
    "input_schema_hash": "workflow_input",
    "output_schema_hash": "workflow_output",
}
#: Schema keywords that change nothing about which data is valid
_ANNOTATIONS = ("$comment", "$id", "$schema", "description", "examples", "title")
#: Schema keywords whose value maps names of any kind to schemas
_NAMED_SCHEMAS = ("$defs", "definitions", "patternProperties", "properties")
#: Schema keywords whose value is data, not a schema
_DATA = ("const", "default", "enum")

__all__ = [
    "PREBUILT_PREFIX",
    "PREBUILT_WORKFLOWS_DIR",
    "ChildRunError",
    "check_pins",
    "child_run_id",
    "load_workflow_file",
    "pinned_config",
    "task_node_paths",
]


class ChildRunError(Exception):
    """A workflow node's child run failed; its ``output`` is kept in the node's result."""

    def __init__(
        self,
        message: str,
        run_id: str,
        output: Optional[Dict[str, Any]] = None,
        rejected: bool = False,
    ):
        super().__init__(message)
        self.run_id = run_id
        self.output = output
        self.rejected = rejected  # by a person (see workflow_exceptions.is_rejection)


def load_workflow_file(
    file: str,
    workflows_dir: Optional[Union[str, Path]] = None,
    assets: Optional[AssetCatalog] = None,
) -> Dict[str, Any]:
    """The workflow definition in ``file``: a prebuilt one (``prebuilt:<file>``),
    else one of ``assets`` (its own backend's workflows) or of ``workflows_dir``.

    Raises:
        WorkflowError: No such file, outside its directory, or not a workflow definition
    """
    try:
        if file.startswith(PREBUILT_PREFIX):
            content = _read(PREBUILT_WORKFLOWS_DIR, file.removeprefix(PREBUILT_PREFIX))
        elif assets is not None:
            asset = assets.backend.get("workflow", file)
            if asset is None:
                raise WorkflowError("no such workflow")
            content = asset.content
        elif workflows_dir is not None:
            content = _read(Path(workflows_dir), file)
        else:
            raise WorkflowError("no workflows directory (WorkflowEngine(workflows_dir=...))")
        definition = json.loads(content)
    except (OSError, ValueError, WorkflowError) as e:
        raise WorkflowError(f"Cannot load workflow '{file}': {e}") from e
    if not isinstance(definition, dict) or not isinstance(definition.get("workflow_id"), str):
        raise WorkflowError(f"Cannot load workflow '{file}': not a workflow definition")
    return definition


def _without_annotations(schema: Any) -> Any:
    """The schema without what only describes it, so that rewording it keeps its hash."""
    if isinstance(schema, list):
        return [_without_annotations(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    result: Dict[str, Any] = {}
    for key, value in schema.items():
        if key in _ANNOTATIONS:
            continue
        if key in _NAMED_SCHEMAS and isinstance(value, dict):
            result[key] = {name: _without_annotations(field) for name, field in value.items()}
        elif key == "required" and isinstance(value, list):
            result[key] = sorted(value, key=str)
        else:
            result[key] = value if key in _DATA else _without_annotations(value)
    return result


def _schema_hash(definition: Dict[str, Any], part: str, resolver: SchemaResolver) -> str:
    """The hash of a workflow's input or output schema, with its references resolved."""
    source = (definition.get(part) or {}).get("schema")
    schema = resolver.resolve_schema(source) if source else {}
    return content_hash(json.dumps(_without_annotations(schema), sort_keys=True))


def pinned_config(
    file: str, definition: Dict[str, Any], resolver: SchemaResolver
) -> Dict[str, Any]:
    """The ``workflow_config`` that runs the workflow in ``file``, pinned to the version
    and the schemas of its ``definition``.

    Raises:
        WorkflowSchemaResolutionError: A schema of the workflow can't be loaded
    """
    hashes = {
        key: _schema_hash(definition, part, resolver) for key, part in _PINNED_SCHEMAS.items()
    }
    return {"workflow": file, "version": str(definition.get("version")), **hashes}


def check_pins(
    config: Dict[str, Any], definition: Dict[str, Any], resolver: SchemaResolver
) -> Optional[str]:
    """Compare a workflow with what a ``workflow_config`` pins: a warning if only its version
    is another one than the schemas were pinned with (None: nothing to say).

    ``resolver`` must have no ``available`` lists: they would change the schemas.

    Raises:
        WorkflowError: A pinned schema changed or, if none is pinned, the version did
    """
    file, pinned, version = config.get("workflow"), config.get("version"), definition.get("version")
    other_version = pinned is not None and pinned != version
    hashes = {key: config[key] for key in _PINNED_SCHEMAS if config.get(key)}
    for key, expected in hashes.items():
        part = _PINNED_SCHEMAS[key]
        actual = _schema_hash(definition, part, resolver)
        if actual != expected:
            since = f" since the pinned version '{pinned}'" if other_version else ""
            raise WorkflowError(
                f"Workflow '{file}' (version '{version}') has another {part.split('_')[1]} "
                f"schema{since}: adapt the node to it, then set {key} to '{actual}'"
            )
    if not other_version:
        return None
    if not hashes:
        raise WorkflowError(f"Workflow '{file}' is version '{version}', not the pinned '{pinned}'")
    return (
        f"Workflow '{file}' is version '{version}', not the pinned '{pinned}'; it runs, as the "
        "pinned schemas are unchanged"
    )


def task_node_paths(
    definition: Any,
    load: Callable[[Dict[str, Any]], Dict[str, Any]],
    calling: Tuple[str, ...] = (),
) -> List[str]:
    """The task nodes of a workflow and of those its workflow nodes run: the nodes that
    need a model, whether or not they will run. One in a child workflow is
    ``<workflow node> > <node>``.

    ``load`` gives the definition of a node's ``workflow_config``. The definition needn't be valid: workflows that can't be loaded or call themselves are left out.
    """
    nodes = definition.get("nodes") if isinstance(definition, dict) else None
    if not isinstance(nodes, list):
        return []
    calling = (*calling, str(definition.get("workflow_id")))
    paths: List[str] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_id, config = node.get("node_id"), node.get("workflow_config")
        if node.get("node_type", "task") == "task":
            paths.append(str(node_id))
        elif isinstance(config, dict) and isinstance(config.get("workflow"), str):
            try:
                child = load(config)
            except WorkflowError:
                continue
            if child["workflow_id"] not in calling:
                paths += [f"{node_id} > {path}" for path in task_node_paths(child, load, calling)]
    return paths


def _read(root: Path, file: str) -> str:
    """The text of ``file`` inside ``root`` (no path leads outside it)."""
    path = (root / file).resolve()
    if not path.is_relative_to(root.resolve()) or path.suffix != ".json":
        raise WorkflowError("not a .json file inside the workflows directory")
    if not path.is_file():
        raise WorkflowError("no such workflow")
    return path.read_text(encoding="utf-8")


def child_run_id(parent_run_id: str, path: str, attempt: int = 1) -> str:
    """The run ID of the child run a workflow node at ``path`` of a run starts
    (``attempt``: its first, or the n-th when the node is run again)."""
    again = f"#{attempt}" if attempt > 1 else ""
    return uuid.uuid5(uuid.NAMESPACE_URL, f"run:{parent_run_id}/{path}{again}").hex
