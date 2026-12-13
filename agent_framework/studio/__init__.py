"""Workflow Studio: a local, read-only web view of recorded workflow runs.

The studio reads the runs a :class:`~agent_framework.core.WorkflowStatusLogger`
stored in a file-backed TinyDB store and shows them in the browser: a run list
with filters and, per run, its workflow graph coloured by node status (see
:mod:`agent_framework.visualization`) plus its node executions and tool calls.
Needs the ``studio`` extra (``pip install "agent-framework[studio]"``)::

    agent-framework studio --store ./data/status.json --workflows ./workflows

or, in Python, ``create_app(store_path, workflows_dir)`` for any ASGI server.

JSON API (all ``GET``):

- ``/api/runs?workflow_id=&status=&limit=``: runs, most recent first, and the
  workflow IDs of all runs (for filters)
- ``/api/runs/{run_id}``: one run with its ``nodes``, ``tool_calls`` and
  ``diagram`` (Mermaid text, or ``null`` without a matching definition)
- ``/api/workflows/{workflow_id}/{version}``: a definition from the workflows
  directory

The store is opened afresh for every request, so runs that another process is
recording show up while they run; the UI polls to refresh them.
"""

import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, Optional, Tuple

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from ..core.nosql_engine import TinyDBEngine
from ..core.status_logger import WorkflowStatusLogger
from ..visualization import node_status, to_mermaid

STATIC_DIR = Path(__file__).resolve().parent / "static"

__all__ = ["create_app", "load_workflows"]


def load_workflows(workflows_dir: Optional[Path]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Workflow definitions in a directory (recursively), by (workflow_id, version).

    Files that are not JSON objects with a ``workflow_id`` are skipped; of
    several files with the same ID and version, the first by path wins.
    """
    workflows: Dict[Tuple[str, str], Dict[str, Any]] = {}
    if workflows_dir is None:
        return workflows
    for path in sorted(Path(workflows_dir).rglob("*.json")):
        try:
            definition = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(definition, dict) and isinstance(definition.get("workflow_id"), str):
            key = (definition["workflow_id"], str(definition.get("version")))
            workflows.setdefault(key, definition)
    return workflows


def create_app(store_path: Path, workflows_dir: Optional[Path] = None) -> Starlette:
    """The studio as an ASGI app.

    Args:
        store_path: The TinyDB file a ``WorkflowStatusLogger`` writes to
        workflows_dir: Directory with workflow definition files, to draw each
            run's graph (matched by ``workflow_id`` and ``version``)
    """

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
        definition = load_workflows(workflows_dir).get(
            (run["workflow_id"], str(run.get("version")))
        )
        run["diagram"] = to_mermaid(definition, node_status(run["nodes"])) if definition else None
        return JSONResponse(run)

    def get_workflow(request: Request) -> JSONResponse:
        key = (request.path_params["workflow_id"], request.path_params["version"])
        definition = load_workflows(workflows_dir).get(key)
        if definition is None:
            return JSONResponse({"error": f"No workflow {key[0]} {key[1]}"}, status_code=404)
        return JSONResponse(definition)

    return Starlette(
        routes=[
            Route("/api/runs", list_runs),
            Route("/api/runs/{run_id}", get_run),
            Route("/api/workflows/{workflow_id}/{version}", get_workflow),
            Mount("/", StaticFiles(directory=STATIC_DIR, html=True)),
        ]
    )
