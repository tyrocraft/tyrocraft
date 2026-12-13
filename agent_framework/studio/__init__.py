"""Workflow Studio: a local, read-only web view of workflow runs and definitions.

The studio reads the runs a :class:`~agent_framework.core.WorkflowStatusLogger`
stored in a file-backed TinyDB store and shows them in the browser: a run list
with filters and, per run, its workflow graph coloured by node status (see
:mod:`agent_framework.visualization`) plus its node executions and tool calls.
It also shows the workflow definitions in a directory: each one's validation
result, graph and execution plan.
Needs the ``studio`` extra (``pip install "agent-framework[studio]"``)::

    agent-framework studio --store ./data/status.json --workflows ./workflows

or, in Python, ``create_app(store_path, workflows_dir)`` for any ASGI server.

JSON API (all ``GET``):

- ``/api/runs?workflow_id=&status=&limit=``: runs, most recent first, and the
  workflow IDs of all runs (for filters)
- ``/api/runs/{run_id}``: one run with its ``nodes``, ``tool_calls``,
  ``diagram`` (Mermaid text) and ``workflow_file`` (both ``null`` without a
  matching definition)
- ``/api/workflows``: the definition files in the workflows directory, each
  with its ID, name, version, node count and validation result
- ``/api/workflows/{file}``: one of those files with its ``definition``,
  ``valid``/``errors``, ``unchecked_references`` (hook and escalation handler
  names, which only the engine that runs the workflow can check), ``diagram``
  and ``plan`` (the execution plan, for a valid definition)

The store and the workflows directory are read afresh for every request, so
runs that another process is recording and files added or changed meanwhile
show up; the UI polls to refresh them.
"""

import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from ..core.dependency_graph import execution_plan
from ..core.nosql_engine import TinyDBEngine
from ..core.status_logger import WorkflowStatusLogger
from ..core.workflow_validator import WorkflowValidator
from ..visualization import node_status, to_mermaid

STATIC_DIR = Path(__file__).resolve().parent / "static"

__all__ = ["create_app", "load_workflows", "scan_workflows"]


def scan_workflows(workflows_dir: Optional[Path]) -> Dict[str, Dict[str, Any]]:
    """The ``*.json`` files in a directory (recursively), by relative path.

    Each entry has ``file`` (the relative path, with ``/``), ``definition``
    (the JSON object, or ``None``) and ``error`` (why the file is not a
    workflow definition: unreadable, not JSON, not an object or no
    ``workflow_id``; else ``None``).
    """
    entries: Dict[str, Dict[str, Any]] = {}
    if workflows_dir is None:
        return entries
    root = Path(workflows_dir)
    for path in sorted(root.rglob("*.json")):
        file = path.relative_to(root).as_posix()
        definition: Any = None
        error: Optional[str] = None
        try:
            definition = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            error = f"Not readable as JSON: {e}"
        if error is None and not isinstance(definition, dict):
            error, definition = "Not a JSON object", None
        elif error is None and not isinstance(definition.get("workflow_id"), str):
            error = "No workflow_id"
        entries[file] = {"file": file, "definition": definition, "error": error}
    return entries


def load_workflows(workflows_dir: Optional[Path]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Workflow definitions in a directory (recursively), by (workflow_id, version).

    Files that are not JSON objects with a ``workflow_id`` are skipped; of
    several files with the same ID and version, the first by path wins.
    """
    return {
        key: entry["definition"]
        for key, entry in _by_id_and_version(scan_workflows(workflows_dir)).items()
    }


def _by_id_and_version(entries: Dict[str, Dict[str, Any]]) -> Dict[Tuple[str, str], Dict[str, Any]]:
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


def _plan(definition: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The execution plan of a valid definition, or None if it can't be planned.

    A definition that turns off ``validation.validate_dependencies`` can pass
    validation with a dependency cycle, which has no execution order.
    """
    try:
        return execution_plan(definition)
    except Exception:  # a viewer must show any file, however malformed
        return None


def _diagram(definition: Dict[str, Any], status: Optional[Dict[str, str]] = None) -> Optional[str]:
    """The Mermaid diagram of a definition, or None if it is too malformed to draw."""
    try:
        return to_mermaid(definition, status)
    except Exception:  # a viewer must show any file, however malformed
        return None


def create_app(store_path: Path, workflows_dir: Optional[Path] = None) -> Starlette:
    """The studio as an ASGI app.

    Args:
        store_path: The TinyDB file a ``WorkflowStatusLogger`` writes to
        workflows_dir: Directory with workflow definition files, to show them
            and to draw each run's graph (matched by ``workflow_id`` and
            ``version``)
    """
    validator = WorkflowValidator()

    @contextmanager
    def status() -> Iterator[WorkflowStatusLogger]:
        # A fresh store per request: TinyDB caches query results per instance
        # and would not see runs another process records meanwhile.
        with TinyDBEngine(str(store_path), auto_create_dir=False) as store:
            yield WorkflowStatusLogger(store=store)

    def list_runs(request: Request) -> JSONResponse:
        params = request.query_params
        limit = params.get("limit", "")
        with status() as logger:
            runs = logger.query(
                workflow_id=params.get("workflow_id") or None,
                status=params.get("status") or None,
                limit=int(limit) if limit.isdigit() else None,
            )
            workflow_ids = sorted({run["workflow_id"] for run in logger.query()})
        return JSONResponse({"runs": runs, "workflow_ids": workflow_ids})

    def get_run(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        with status() as logger:
            run = logger.get_run(run_id)
            if run is None:
                return JSONResponse({"error": f"No run '{run_id}'"}, status_code=404)
            run["tool_calls"] = logger.get_tool_calls(run_id)
        entry = _by_id_and_version(scan_workflows(workflows_dir)).get(
            (run["workflow_id"], str(run.get("version")))
        )
        run["workflow_file"] = entry["file"] if entry else None
        run["diagram"] = _diagram(entry["definition"], node_status(run["nodes"])) if entry else None
        return JSONResponse(run)

    def validate(entry: Dict[str, Any]) -> Tuple[bool, List[str]]:
        if entry["error"] is not None:
            return False, [entry["error"]]
        return validator.validate(entry["definition"])

    def list_workflows(request: Request) -> JSONResponse:
        workflows = []
        for entry in scan_workflows(workflows_dir).values():
            definition = entry["definition"] or {}
            nodes = definition.get("nodes")
            valid, errors = validate(entry)
            workflows.append(
                {
                    "file": entry["file"],
                    "workflow_id": definition.get("workflow_id"),
                    "workflow_name": definition.get("workflow_name"),
                    "version": definition.get("version"),
                    "node_count": len(nodes) if isinstance(nodes, list) else None,
                    "valid": valid,
                    "error_count": len(errors),
                }
            )
        directory = str(workflows_dir) if workflows_dir is not None else None
        return JSONResponse({"directory": directory, "workflows": workflows})

    def get_workflow(request: Request) -> JSONResponse:
        file = request.path_params["file"]
        entry = scan_workflows(workflows_dir).get(file)  # only files in the directory
        if entry is None:
            return JSONResponse({"error": f"No workflow file '{file}'"}, status_code=404)
        definition = entry["definition"]
        valid, errors = validate(entry)
        return JSONResponse(
            {
                "file": file,
                "definition": definition,
                "valid": valid,
                "errors": errors,
                "unchecked_references": unchecked_references(definition) if definition else [],
                "diagram": _diagram(definition) if definition else None,
                "plan": _plan(definition) if valid else None,
            }
        )

    return Starlette(
        routes=[
            Route("/api/runs", list_runs),
            Route("/api/runs/{run_id}", get_run),
            Route("/api/workflows", list_workflows),
            Route("/api/workflows/{file:path}", get_workflow),
            Mount("/", StaticFiles(directory=STATIC_DIR, html=True)),
        ]
    )
