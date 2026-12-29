"""Workflow catalog use cases: workflows, schemas and stored asset versions.

Shared by the Studio API (and later the CLI and MCP server). Every use case takes
the :class:`~tyrocraft.application.context.AppContext` first and returns
a model of :mod:`.models`; failures raise :mod:`~tyrocraft.application.errors`.

Workflow files come from the workflows directory, or the store when assets are
kept there, then the package's prebuilt workflows (``prebuilt:<file>``, read-only).
Saves never overwrite a file; in the store they add a revision.
"""

import hashlib
import json
import logging
import os
import shutil
import sys
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Dict, Iterable, Iterator, List, Optional, Tuple, get_args

from ..bpmn_export import to_bpmn
from ..core import PREBUILT_WORKFLOWS_DIR
from ..core.assets import AssetCatalog, AssetError
from ..core.dependency_graph import execution_plan
from ..core.mapping_fields import field_problems, source_schemas
from ..core.nodes.task import task_prompt_template
from ..core.schema_loader import DEFAULT_SCHEMA_DIRECTORY, SchemaLoader
from ..core.schema_resolver import SchemaResolver
from ..core.subworkflows import check_pins, load_workflow_file, task_node_paths
from ..core.workflow_exceptions import WorkflowError
from ..core.workflow_validator import WorkflowValidator
from ..dry_run import full_instance
from ..visualization import to_graph, to_mermaid
from . import settings as settings_uc
from .errors import BadRequest, Conflict, Invalid, NotFound
from .models import (
    AssetHistory,
    AssetVersion,
    ExportMode,
    SavedWorkflow,
    SchemaDetail,
    SchemaList,
    WorkflowDescription,
    WorkflowDetail,
    WorkflowExport,
    WorkflowList,
    WorkflowSummary,
)
from .roles import signed
from .workflow_export import UnresolvedReferences, inline_references

if TYPE_CHECKING:
    from .context import AppContext

logger = logging.getLogger(__name__)

PREBUILT_PREFIX = "prebuilt:"

Record = Dict[str, Any]


def scan_workflows(workflows_dir: Optional[Path]) -> Dict[str, Dict[str, Any]]:
    """The ``*.json`` files in a directory (recursively), by relative path.

    Each entry has ``file`` (the relative path, with ``/``), ``definition``
    (the JSON object, or ``None``) and ``error`` (why the file is not a
    workflow definition: unreadable, not JSON, not an object or no
    ``workflow_id``; else ``None``), and ``content_version``, a hash of what was read.
    """
    entries: Dict[str, Dict[str, Any]] = {}
    if workflows_dir is None:
        return entries
    root = Path(workflows_dir)
    for path in sorted(root.rglob("*.json")):
        file = path.relative_to(root).as_posix()
        try:
            body = path.read_bytes()
            entries[file] = {
                "file": file,
                "content_version": _hash(body),
                **classify(json.loads(body.decode("utf-8"))),
            }
        except (OSError, ValueError) as e:
            entries[file] = {
                "file": file,
                "definition": None,
                "error": f"Not readable as JSON: {e}",
            }
    return entries


def classify(document: Any) -> Dict[str, Any]:
    """``definition`` and ``error`` (why it is not a workflow definition) of a JSON document."""
    if not isinstance(document, dict):
        return {"definition": None, "error": "Not a JSON object"}
    if not isinstance(document.get("workflow_id"), str):
        return {"definition": document, "error": "No workflow_id"}
    return {"definition": document, "error": None}


def load_workflows(workflows_dir: Optional[Path]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Workflow definitions in a directory (recursively), by (workflow_id, version).

    Files that are not JSON objects with a ``workflow_id`` are skipped; of
    several files with the same ID and version, the first by path wins.
    """
    return {
        key: entry["definition"]
        for key, entry in by_id_and_version(scan_workflows(workflows_dir)).items()
    }


def workflow_files(
    workflows_dir: Optional[Path], stored: Optional[AssetCatalog] = None
) -> Dict[str, Dict[str, Any]]:
    """The workflows directory's files (or ``stored`` ones), then the package's prebuilt workflows.

    Prebuilt ones are keyed ``prebuilt:<file>`` and marked ``prebuilt``; they are
    read-only (saves only go into the workflows directory, or the store). Coming
    second, a file of yours with the same workflow ID and version wins for run
    graphs. A stored workflow's entry also has its ``revision``.
    """
    entries = scan_workflows(workflows_dir) if stored is None else _stored_workflows(stored)
    for file, entry in scan_workflows(PREBUILT_WORKFLOWS_DIR).items():
        key = PREBUILT_PREFIX + file
        entries.setdefault(key, {**entry, "file": key, "prebuilt": True})
    return entries


def _in_utc(moment: str) -> str:
    time = datetime.fromisoformat(moment)
    return (time if time.tzinfo else time.replace(tzinfo=UTC)).isoformat()


def _stored_workflows(catalog: AssetCatalog) -> Dict[str, Dict[str, Any]]:
    """The latest version of each workflow in the catalog's store, as scan_workflows lists files."""
    entries: Dict[str, Dict[str, Any]] = {}
    for asset in catalog.backend.list("workflow"):
        try:
            entry = classify(asset.json())
        except ValueError as e:
            entry = {"definition": None, "error": f"Not readable as JSON: {e}"}
        at = asset.created_at  # stored in UTC without saying so
        saved = {"saved_at": at and _in_utc(at), "saved_by": asset.created_by}
        entries[asset.path] = {"file": asset.path, "revision": asset.revision, **saved, **entry}
    return entries


def by_id_and_version(entries: Dict[str, Dict[str, Any]]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Scanned workflow definitions by (workflow_id, version); the first by path wins."""
    found: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for entry in entries.values():
        if entry["error"] is None:
            definition = entry["definition"]
            found.setdefault((definition["workflow_id"], str(definition.get("version"))), entry)
    return found


def unchecked_references(definition: Dict[str, Any]) -> List[Dict[str, str]]:
    """Hook and escalation handler names a definition references.

    The engine that runs the workflow checks them against the functions its
    application registers, which a validator of the definition alone can't see.
    """
    references: List[Dict[str, str]] = []
    hooks = definition.get("hooks")
    for hook, name in (hooks if isinstance(hooks, dict) else {}).items():
        references.append({"where": f"hooks.{hook}", "name": str(name)})
    global_config = definition.get("global_config")
    owners = [
        (
            "global_config.default_error_handling",
            global_config.get("default_error_handling")
            if isinstance(global_config, dict)
            else None,
        )
    ]
    nodes = definition.get("nodes")
    for node in nodes if isinstance(nodes, list) else []:
        if isinstance(node, dict):
            owners.append((f"{node.get('node_id')}.error_handling", node.get("error_handling")))
    for where, handling in owners:
        name = handling.get("escalation_handler") if isinstance(handling, dict) else None
        if name is not None:
            references.append({"where": f"{where}.escalation_handler", "name": str(name)})
    return references


def schema_references(definition: Any) -> List[Dict[str, str]]:
    """The schema files a definition references: ``{"where", "name"}`` each.

    ``name`` is the schema's name for the schema loader (its path in a schema
    directory, without ``.json``); ``where`` starts with the node ID for
    references in a node. File references to prompts are left out.
    """
    references: List[Dict[str, str]] = []

    def visit(value: Any, where: str) -> None:
        if isinstance(value, list):
            for i, item in enumerate(value):
                node_id = (
                    item.get("node_id") if where == "nodes" and isinstance(item, dict) else None
                )
                visit(item, node_id if isinstance(node_id, str) else f"{where}[{i}]")
            return
        if not isinstance(value, dict):
            return
        kind = value.get("source_type")
        target = value.get("file_path") if kind == "file" else value.get("reference")
        if kind in ("file", "reference") and isinstance(target, str):
            name = target.split("#", 1)[0] if kind == "reference" else target
            if kind == "reference" or name.endswith(".json"):  # else a prompt file
                name = name.removeprefix("./").removesuffix(".json")
                if name:
                    references.append({"where": where, "name": name})
            return
        for key, item in value.items():
            visit(item, f"{where}.{key}" if where else key)

    visit(definition, "")
    return references


def _schema_files(loader: SchemaLoader) -> Dict[str, Dict[str, Any]]:
    """Every schema the loader can load, by name, in its search order.

    The first directory with a name wins, as in the loader; ``shadows`` says
    that a later (e.g. bundled) directory has a schema of the same name.
    Files (or symlinks) that lead out of their directory are left out.
    """
    schemas: Dict[str, Dict[str, Any]] = {}
    if not loader.schema_directories:  # from a catalog: the store, then the bundled schemas
        for backend in loader.assets.sources:
            for asset in backend.list("schema"):
                name = asset.path.removesuffix(".json")
                if name in schemas:
                    schemas[name]["shadows"] = True
                    continue
                schemas[name] = _schema_entry(
                    name, "yours" if asset.source == "store" else "bundled", asset.source
                )
                _describe_schema(schemas[name], asset.content)
        return schemas
    for directory in loader.schema_directories:
        source = "bundled" if directory == DEFAULT_SCHEMA_DIRECTORY.resolve() else "yours"
        for path in sorted(directory.rglob("*.json")):
            if not path.resolve().is_relative_to(directory):
                continue
            name = path.relative_to(directory).with_suffix("").as_posix()
            if name in schemas:
                schemas[name]["shadows"] = True
                continue
            entry = _schema_entry(name, source, str(path))
            try:
                _describe_schema(entry, path.read_text(encoding="utf-8"))
            except OSError as e:
                entry["error"] = f"Can't be read: {e}"
            schemas[name] = entry
    return schemas


def _schema_entry(name: str, source: str, path: str) -> Dict[str, Any]:
    return {
        "name": name,
        "source": source,
        "path": path,
        "shadows": False,
        "title": None,
        "description": None,
        "error": None,
    }


def _describe_schema(entry: Dict[str, Any], content: str) -> None:
    """Fill a schema entry's title and description from its content, or its error."""
    try:
        document = json.loads(content)
        if not isinstance(document, dict):
            raise ValueError(f"not a JSON object but {type(document).__name__}")
        for key in ("title", "description"):
            if isinstance(document.get(key), str):
                entry[key] = document[key]
    except ValueError as e:
        entry["error"] = f"Can't be read: {e}"


def _save_path(root: Path, file: str) -> Optional[Path]:
    """Where to save ``file`` inside ``root``, or None if the name may not be used.

    The name must be a relative ``/``-separated path ending in ``.json``,
    without empty, ``.``, ``..`` or hidden (``.``-prefixed) parts or
    backslashes, must not start like a prebuilt workflow's (``prebuilt:``),
    and must resolve inside ``root`` (no symlink out of it).
    """
    parts = file.split("/")
    if (
        "\\" in file
        or file.startswith(PREBUILT_PREFIX)
        or not file.endswith(".json")
        or any(part in ("", ".", "..") or part.startswith(".") for part in parts)
    ):
        return None
    root = root.resolve()
    target = (root / Path(*parts)).resolve()
    return target if target.is_relative_to(root) and target != root else None


def _create_file(target: Path, body: bytes) -> None:
    """Write a new file; raises FileExistsError rather than overwrite one."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "xb") as f:  # exclusive: never replaces an existing file
        f.write(body)


def diagram(
    definition: Dict[str, Any],
    status: Optional[Dict[str, str]] = None,
    rejected: Iterable[str] = (),
) -> Optional[str]:
    """The Mermaid diagram of a definition, or None if it is too malformed to draw."""
    try:
        return to_mermaid(definition, status, rejected)
    except Exception:  # a viewer must show any file, however malformed
        return None


def graph(
    definition: Dict[str, Any],
    status: Optional[Dict[str, str]] = None,
    rejected: Iterable[str] = (),
) -> Optional[Dict[str, Any]]:
    """The graph of a definition as data, or None if it is too malformed to draw."""
    try:
        return to_graph(definition, status, rejected)
    except Exception:  # as diagram
        return None


def validator(ctx: "AppContext") -> WorkflowValidator:
    """The validator for the current assets (the store's schemas when assets are stored)."""
    assets = ctx.catalog()
    return WorkflowValidator(ctx.schema_loader(assets)) if assets else ctx.validator


def _validate(
    ctx: "AppContext", entry: Record, checker: Optional[WorkflowValidator] = None
) -> Tuple[bool, List[str]]:
    if entry["error"] is not None:
        return False, [entry["error"]]
    return (checker or validator(ctx)).validate(entry["definition"])


def describe(ctx: "AppContext", entry: Record) -> Record:
    """A scanned entry's definition with its validation, references, graph, plan and prompts."""
    definition = entry["definition"]
    valid, errors = _validate(ctx, entry)
    return {
        "definition": definition,
        "valid": valid,
        "errors": errors,
        "checks_skipped": [] if valid else ctx.validator.skipped_checks(definition),
        "unchecked_references": unchecked_references(definition) if definition else [],
        "schemas": schema_references(definition) if definition else [],
        "diagram": diagram(definition) if definition else None,
        "graph": graph(definition) if definition else None,
        "plan": execution_plan(definition) if valid else None,
        "prompts": prompt_templates(ctx, definition) if definition else {},
    }


def prompt_templates(ctx: "AppContext", definition: Record) -> Dict[str, Dict[str, str]]:
    """Each task node's prompt template, or why it can't be built.

    Fresh loaders per call, so edits to prompt and schema files show up.
    """
    assets = ctx.catalog()
    resolver = SchemaResolver(ctx.schema_loader(assets), ctx.prompt_loader(assets))
    templates: Dict[str, Dict[str, str]] = {}
    nodes = definition.get("nodes")
    for node in nodes if isinstance(nodes, list) else []:
        if not (
            isinstance(node, dict)
            and node.get("node_type", "task") == "task"
            and isinstance(node.get("node_id"), str)
            and isinstance(node.get("agent_component"), dict)
        ):
            continue
        try:
            templates[node["node_id"]] = {
                "template": task_prompt_template(node, definition, resolver)
            }
        except Exception as e:  # shown on the page instead of the template
            templates[node["node_id"]] = {"error": str(e)}
    return templates


def example_input(ctx: "AppContext", definition: Record) -> Any:
    """The first example input, else one with every property of the input schema."""
    examples = definition["workflow_input"].get("examples")
    if examples:
        return examples[0]
    return full_instance(_own_schemas(ctx, definition).get("workflow_input"))


def list_workflows(ctx: "AppContext") -> WorkflowList:
    """Every listed workflow file (yours, then prebuilt) with its validity."""
    workflows = []
    checker = validator(ctx)
    for entry in ctx.workflow_files().values():
        definition = entry["definition"] or {}
        nodes = definition.get("nodes")
        valid, errors = _validate(ctx, entry, checker)
        workflows.append(
            WorkflowSummary.model_validate(
                {
                    "file": entry["file"],
                    "prebuilt": entry.get("prebuilt", False),
                    "revision": entry.get("revision"),
                    "workflow_id": definition.get("workflow_id"),
                    "workflow_name": definition.get("workflow_name"),
                    "description": description
                    if isinstance(description := definition.get("description"), str)
                    else None,
                    "version": definition.get("version"),
                    "node_count": len(nodes) if isinstance(nodes, list) else None,
                    "valid": valid,
                    "error_count": len(errors),
                }
            )
        )
    directory = str(ctx.workflows_dir) if ctx.workflows_dir is not None else None
    stored = ctx.settings.assets == "store"
    return WorkflowList(directory=None if stored else directory, store=stored, workflows=workflows)


def get_workflow(ctx: "AppContext", file: str) -> WorkflowDetail:
    """A listed workflow file described, with its schemas and how to run it.

    Raises:
        NotFound: No such listed file
    """
    entry = ctx.workflow_files().get(file)  # only listed files
    if entry is None:
        raise NotFound(f"No workflow file '{file}'")
    detail = describe(ctx, entry)
    run = _run_form(ctx, entry["definition"], detail["valid"])
    schemas = _own_schemas(ctx, entry["definition"]) if detail["valid"] else {}
    return WorkflowDetail.model_validate(
        {
            "file": file,
            "prebuilt": entry.get("prebuilt", False),
            **{key: entry.get(key) for key in ("revision", "saved_at", "saved_by")},
            "content_version": _content_version(entry),
            **detail,
            "input_schema": schemas.get("workflow_input"),
            "output_schema": schemas.get("workflow_output"),
            "run": run,
        }
    )


def _own_schemas(ctx: "AppContext", definition: Record) -> Dict[str, Any]:
    """The workflow's resolved input and output schema; one that can't be found is left out,
    and among the warnings of the run form."""
    resolver = SchemaResolver(ctx.schema_loader(ctx.catalog()))
    found: Dict[str, Any] = {}
    for name in ("workflow_input", "workflow_output"):
        try:
            found[name] = resolver.resolve_schema(definition[name]["schema"], node_id=name)
        except (KeyError, WorkflowError):
            continue
    return found


def export_workflow(ctx: "AppContext", file: str, mode: ExportMode = "stored") -> WorkflowExport:
    """A listed workflow file to download: its ``name`` and ``content``.

    ``stored``: the file as saved, byte for byte. ``self_contained``: its
    definition with every schema and prompt reference inlined
    (:func:`~tyrocraft.application.workflow_export.inline_references`, with the
    studio's loaders), as ``<name>_self_contained.json``; ``metadata.exported``
    also lists the hook and escalation handler names left as names
    (``unchecked_references``: they name code). ``bpmn``: a BPMN 2.0 diagram with the
    self-contained definition in it, which can be imported anywhere, as ``<name>.bpmn``;
    ``bpmn_diagram``: the diagram only, without prompts, schemas and conditions, as
    ``<name>_diagram.bpmn`` (:func:`~tyrocraft.bpmn_export.to_bpmn`).

    Raises:
        NotFound: No such listed file
        BadRequest: An unknown mode
        Invalid: Not a workflow definition, references that resolve to
            nothing (``errors``: ``where: name (why)``), or nodes that can't be drawn
    """
    entry = ctx.workflow_files().get(file)  # only listed files: nothing outside the folders
    if entry is None:
        raise NotFound(f"No workflow file '{file}'")
    name = PurePosixPath(file.removeprefix(PREBUILT_PREFIX)).name
    if mode == "stored":
        return WorkflowExport(name=name, content=_stored_content(ctx, entry))
    if mode not in get_args(ExportMode):
        raise BadRequest(f"Unknown mode '{mode}': use {', '.join(get_args(ExportMode))}")
    if entry["error"] is not None:
        raise Invalid(f"'{file}' is not a workflow definition", errors=[entry["error"]])
    name = name.removesuffix(".json")
    if mode == "bpmn_diagram":
        content = _drawn(ctx, file, entry["definition"], configuration=False)
        return WorkflowExport(name=f"{name}_diagram.bpmn", content=content)
    assets = ctx.catalog()
    try:
        exported = inline_references(
            entry["definition"], ctx.schema_loader(assets), ctx.prompt_loader(assets)
        )
    except UnresolvedReferences as e:
        raise Invalid("Some references can't be resolved", errors=e.missing) from e
    metadata = exported.get("metadata")
    if isinstance(metadata, dict):
        metadata["exported"]["unchecked_references"] = unchecked_references(exported)
    if mode == "bpmn":
        content = _drawn(ctx, file, exported, configuration=True)
        return WorkflowExport(name=f"{name}.bpmn", content=content)
    return WorkflowExport(
        name=f"{name}_self_contained.json",
        content=json.dumps(exported, indent=2, ensure_ascii=False) + "\n",
    )


def _drawn(ctx: "AppContext", file: str, definition: Record, configuration: bool) -> str:
    called = {}
    for node in definition.get("nodes") or []:
        child = (node.get("workflow_config") or {}).get("workflow")
        if child:
            try:
                called[child] = load_workflow_file(child, ctx.workflows_dir, ctx.catalog())
            except WorkflowError as e:  # drawn without its ID
                logger.info("%s", e)
    ids = {child: called_definition["workflow_id"] for child, called_definition in called.items()}
    try:
        return to_bpmn(definition, configuration, ids)
    except ValueError as e:
        raise Invalid(f"'{file}' can't be drawn", errors=[str(e)]) from e


def _stored_content(ctx: "AppContext", entry: Record) -> str:
    """A listed workflow file's text, as saved: from the package, the store or the directory."""
    file = entry["file"]
    if entry.get("prebuilt"):
        path = PREBUILT_WORKFLOWS_DIR / file.removeprefix(PREBUILT_PREFIX)
    elif (assets := ctx.catalog()) is not None:
        return assets.get("workflow", file).content
    else:
        assert ctx.workflows_dir is not None  # listed, so there is a directory
        path = Path(ctx.workflows_dir) / file
    content: str = path.read_bytes().decode("utf-8")  # no newline translation: byte for byte
    return content


def validate_workflow(ctx: "AppContext", document: Any) -> WorkflowDescription:
    """A (parsed JSON) document described as :func:`describe` does, with how to run it;
    never raises for it."""
    entry = classify(document)
    detail = describe(ctx, entry)
    run = _run_form(ctx, entry["definition"], detail["valid"])
    return WorkflowDescription.model_validate({**detail, "run": run})


def _run_form(ctx: "AppContext", definition: Any, valid: bool) -> Record:
    """How to run a definition: whether it needs a model and a real run can start, with
    which model, an example input and the task nodes whose model nothing lists."""
    assets = ctx.catalog()
    needs_model = bool(
        task_node_paths(
            definition,
            lambda config: load_workflow_file(config["workflow"], ctx.workflows_dir, assets),
        )
    )
    return {
        "available": ctx.llm_client is not None or not needs_model,
        "needs_model": needs_model,
        "model": ctx.default_model,
        "input": example_input(ctx, definition) if valid else None,
        "warnings": _schema_warnings(ctx, definition)
        + _unknown_models(ctx, definition)
        + _pin_warnings(ctx, definition)
        if valid
        else [],
    }


def _schema_warnings(ctx: "AppContext", definition: Record) -> List[str]:
    """Schemas that can't be found, and fields that mappings read but no schema declares. What
    would stop a run comes first (``WorkflowEngine.preflight``)."""
    assets = ctx.catalog()
    resolver = SchemaResolver(ctx.schema_loader(assets), ctx.prompt_loader(assets))
    schemas, problems = source_schemas(definition, resolver)
    errors, warnings = field_problems(definition, schemas)
    return [*problems, *errors, *warnings]


def _pin_warnings(ctx: "AppContext", definition: Record) -> List[str]:
    """The workflow nodes whose workflow can't be loaded or isn't the version or doesn't have
    the schemas they pin."""
    assets = ctx.catalog()
    resolver = SchemaResolver(ctx.schema_loader(assets))
    warnings = []
    for node in definition.get("nodes") or []:
        config = node.get("workflow_config")
        if not config:
            continue
        try:
            child = load_workflow_file(config["workflow"], ctx.workflows_dir, assets)
            warning = check_pins(config, child, resolver)
        except WorkflowError as e:
            warning = str(e)
        if warning:
            warnings.append(f"Node '{node['node_id']}': {warning}")
    return warnings


def _unknown_models(ctx: "AppContext", definition: Record) -> List[str]:
    """Why task nodes' ``selected_model`` may not exist: one per node whose model (not a
    ``${...}`` template) neither the model registry nor the server lists. None when
    nothing lists models (no registry, a server that can't be asked)."""
    chosen = {
        node["node_id"]: model
        for node in definition.get("nodes") or []
        if isinstance(node, dict)
        and isinstance(
            model := ((node.get("agent_component") or {}).get("model_requirements") or {}).get(
                "selected_model"
            ),
            str,
        )
        and "${" not in model
    }
    if not chosen:
        return []
    listed = settings_uc.list_models(ctx)
    if not listed.models:
        return []
    known = {model.model_id for model in listed.models}
    return [
        f"Node '{node_id}': model '{model}' is listed neither by the model registry nor by "
        "the server (fine if it is served elsewhere)"
        for node_id, model in chosen.items()
        if model not in known
    ]


def check_save_target(ctx: "AppContext", file: str) -> Optional[Path]:
    """Where :func:`save_workflow` would save ``file``: a path, or None for the store.

    Raises:
        BadRequest: A prebuilt or unusable file name
        NotFound: No workflows directory to save to
    """
    if ctx.settings.assets == "store":
        if file.startswith(PREBUILT_PREFIX):
            raise BadRequest("Prebuilt workflows are read-only")
        return None
    if ctx.workflows_dir is None:
        raise NotFound("No workflows directory to save to")
    target = _save_path(Path(ctx.workflows_dir), file)
    if target is None:
        raise BadRequest(
            f"'{file}' is not a file name inside the workflows directory: "
            "use a relative path ending in .json, without '..' or hidden parts"
        )
    return target


def _check_unchanged(file: str, replaces: str, current: Optional[str]) -> None:
    if current is None:
        raise Conflict(f"There is no '{file}' to replace")
    if current != replaces:
        raise Conflict(
            f"'{file}' was changed meanwhile (it is version {current}, not {replaces}): "
            "get it again and repeat your change"
        )


def _content_version(entry: Record) -> Optional[str]:
    """What a listed workflow's content is known by: its revision, or a hash of its file; None
    for prebuilt ones, which nothing replaces."""
    if entry.get("revision") is not None:
        return f"r{entry['revision']}"
    return None if entry.get("prebuilt") else entry.get("content_version")


def _hash(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()[:16]


@contextmanager
def _directory_lock(directory: Path) -> Iterator[None]:
    """Lets one thread or process at a time replace files in ``directory``."""
    if sys.platform == "win32":  # not supported; without a lock between processes there
        yield
        return
    import fcntl

    handle = os.open(directory, os.O_RDONLY)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        os.close(handle)  # and with it the lock


def _replace_file(file: str, target: Path, body: bytes, replaces: str) -> None:
    """Overwrite ``target`` if it is still the version ``replaces``."""
    if not target.is_file():
        _check_unchanged(file, replaces, None)
    temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    with _directory_lock(target.parent):
        _check_unchanged(file, replaces, _hash(target.read_bytes()))
        try:
            temporary.write_bytes(body)
            shutil.copymode(target, temporary)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)


def save_workflow(
    ctx: "AppContext",
    file: str,
    body: bytes,
    replaces: Optional[str] = None,
    author: Optional[str] = None,
) -> SavedWorkflow:
    """Save a valid workflow (JSON ``body``) as a new file, or a new store revision.

    ``replaces``: the ``content_version`` that the change is based on. A file is only then
    overwritten, and nothing is saved if somebody changed it meanwhile. ``author`` is
    recorded with a store revision.

    Returns the description with ``file`` (and ``revision`` in the store).

    Raises:
        BadRequest: As :func:`check_save_target`, or the store refuses the path
        NotFound: As :func:`check_save_target`
        Invalid: The workflow isn't valid (``errors``)
        Conflict: The file exists, or isn't the version it ``replaces`` any more
    """
    target = check_save_target(ctx, file)
    detail = describe(ctx, classify(json.loads(body)))
    if not detail["valid"]:
        raise Invalid("Only a valid workflow can be saved", errors=detail["errors"])
    if target is None:
        assets = ctx.catalog()
        assert assets is not None
        try:
            with ctx.run_store().transaction():
                if replaces is not None:
                    listed = ctx.workflow_files().get(file, {})
                    _check_unchanged(file, replaces, _content_version(listed))
                saved = assets.save("workflow", file, body.decode("utf-8"), author=signed(author))
        except AssetError as e:
            raise BadRequest(str(e)) from e
        logger.info("Workflow %s saved, revision %s", file, saved.revision)
        stored = {"revision": saved.revision, "content_version": f"r{saved.revision}"}
        return SavedWorkflow.model_validate({"file": file, **stored, **detail})
    result = SavedWorkflow.model_validate({"file": file, "content_version": _hash(body), **detail})
    if replaces is not None:
        _replace_file(file, target, body, replaces)
        logger.info("Workflow %s replaced", file)
        return result
    try:
        ctx.groups.check(ctx.group)  # writing would make the folder of a deleted one again
        _create_file(target, body)
    except FileExistsError:
        raise Conflict(f"'{file}' already exists; the studio never overwrites files") from None
    logger.info("Workflow %s saved", file)
    return result


def _schema_uses(ctx: "AppContext") -> Dict[str, List[Record]]:
    """Schema name -> where the listed workflow files (yours, then prebuilt) use it."""
    uses: Dict[str, List[Record]] = {}
    for entry in ctx.workflow_files().values():
        definition = entry["definition"]
        if not isinstance(definition, dict):
            continue
        for reference in schema_references(definition):
            uses.setdefault(reference["name"], []).append(
                {
                    "file": entry["file"],
                    "prebuilt": entry.get("prebuilt", False),
                    "workflow_id": definition.get("workflow_id"),
                    "workflow_name": definition.get("workflow_name"),
                    "where": reference["where"],
                }
            )
    return uses


def list_schemas(ctx: "AppContext") -> SchemaList:
    """Every loadable schema with how many workflows use it, and the directories searched."""
    loader = ctx.schema_loader()  # fresh per call: files may change
    uses = _schema_uses(ctx)
    schemas = [
        {**entry, "used_by": len(uses.get(name, []))}
        for name, entry in _schema_files(loader).items()
    ]
    directories = [
        {
            "path": str(directory),
            "source": "bundled" if directory == DEFAULT_SCHEMA_DIRECTORY.resolve() else "yours",
        }
        for directory in loader.schema_directories
    ] or [{"path": "store", "source": "yours"}, {"path": "bundled", "source": "bundled"}]
    return SchemaList.model_validate({"directories": directories, "schemas": schemas})


def get_schema(ctx: "AppContext", name: str) -> SchemaDetail:
    """A listed schema (``.json`` optional), raw and resolved, with where it's used.

    Raises:
        NotFound: No such listed schema
    """
    name = name.removesuffix(".json")
    loader = ctx.schema_loader()
    entry = _schema_files(loader).get(name)  # only listed files
    if entry is None:
        raise NotFound(f"No schema '{name}'")
    raw: Any = None
    resolved: Any = None
    error = entry["error"]
    if error is None:
        try:
            raw = loader.load_schema(name)
            resolved = loader.get_resolved_schema(name)
        except Exception as e:  # shown on the page: a schema the engine can't use
            error = str(e)
    return SchemaDetail.model_validate(
        {
            **entry,
            "error": error,
            "raw": raw,
            "resolved": resolved,
            "used_by": _schema_uses(ctx).get(name, []),
        }
    )


def asset_history(ctx: "AppContext", kind: str, path: str) -> AssetHistory:
    """Every stored version of a workflow, schema or prompt, oldest first.

    Raises:
        NotFound: Assets are kept as files, or nothing is stored at the path
        BadRequest: An unknown kind or unusable path
    """
    assets = ctx.catalog()
    if assets is None:
        raise NotFound("Assets are kept as files: no versions")
    try:
        versions = assets.history(kind, path)
    except AssetError as e:
        raise BadRequest(str(e)) from e
    if not versions:
        raise NotFound(f"No stored {kind} {path}")
    return AssetHistory(
        kind=kind,
        path=path,
        versions=[
            AssetVersion(
                revision=v.revision,
                hash=v.hash,
                created_at=v.created_at,
                created_by=v.created_by,
                content=v.content,
            )
            for v in versions
        ],
    )
