"""The ``agent-framework`` command.

agent-framework studio --store ./data/status.json --workflows ./workflows
agent-framework studio --store ./data/status.json --workflows ./workflows \
    --base-url http://localhost:8000/v1 --model Qwen/Qwen2.5-7B-Instruct
agent-framework studio --store sqlite:///data/status.sqlite  # created if missing
agent-framework studio --settings ./studio.json  # with "store" set in it
agent-framework studio --store sqlite:///data/project.sqlite --assets store
agent-framework assets import sqlite:///data/project.sqlite --workflows ./workflows \
    --schemas ./schemas --prompts ./prompts
agent-framework assets export sqlite:///data/project.sqlite ./exported
agent-framework store copy ./data/status.json sqlite:///data/status.sqlite
agent-framework mcp --settings ./studio.json            # MCP server over stdio
agent-framework mcp --store ./data/status.json --http --port 8766
agent-framework analytics --store ./data/status.json            # every workflow (JSON)
agent-framework analytics feedback_pipeline --store ./data/status.json --last all
agent-framework analytics feedback_pipeline --node classify --store ./data/status.json
"""

import argparse
from pathlib import Path
from typing import Any, List, Optional


def main(argv: Optional[List[str]] = None) -> None:
    """Parse the command line and run the chosen command."""
    parser = argparse.ArgumentParser(prog="agent-framework")
    commands = parser.add_subparsers(dest="command", required=True)
    studio = commands.add_parser(
        "studio", help="Serve the Workflow Studio, a web view of workflows and their runs"
    )
    _add_studio_options(studio)
    studio.add_argument("--host", default="127.0.0.1", help="Address to bind (default: 127.0.0.1)")
    studio.add_argument("--port", type=int, default=8765, help="Port (default: 8765)")
    mcp = commands.add_parser(
        "mcp",
        help="Serve the framework as an MCP server (stdio): list, build, save, validate and run "
        "workflows, with the studio's settings, store and runs",
    )
    _add_studio_options(mcp)
    mcp.add_argument(
        "--http", action="store_true", help="Serve streamable HTTP (at /mcp) instead of stdio"
    )
    mcp.add_argument("--host", default="127.0.0.1", help="Address to bind with --http")
    mcp.add_argument("--port", type=int, default=8766, help="Port with --http (default: 8766)")
    assets = commands.add_parser(
        "assets", help="Copy workflows, schemas and prompts between directories and a store"
    )
    actions = assets.add_subparsers(dest="action", required=True)
    importing = actions.add_parser(
        "import", help="Save the files of the directories given in the store, as new versions"
    )
    importing.add_argument("store", help="The store (TinyDB .json, .sqlite or sqlite:///path)")
    for kind in ("workflows", "schemas", "prompts"):
        importing.add_argument(f"--{kind}", type=Path, metavar="DIR", help=f"Your {kind}")
    exporting = actions.add_parser(
        "export",
        help="Write the latest version of every stored asset to DIR/workflows, DIR/schemas and "
        "DIR/prompts (replacing files of the same path)",
    )
    exporting.add_argument("store", help="The store to export")
    exporting.add_argument("directory", type=Path, help="Where to write the files")
    store = commands.add_parser("store", help="Move a project's data to another store")
    store_actions = store.add_subparsers(dest="action", required=True)
    copying = store_actions.add_parser(
        "copy",
        help="Copy everything (runs, Inbox items, logs, assets with every revision, ...) to an "
        "empty store, e.g. from TinyDB to SQLite; the source is left as it is",
    )
    copying.add_argument(
        "source", help="The store to copy (TinyDB .json, .sqlite or sqlite:///path)"
    )
    copying.add_argument("target", help="The new store: empty or missing (created)")
    analytics = commands.add_parser(
        "analytics",
        help="Workflow analytics as JSON: every workflow, one workflow (KPIs, history, "
        "recommendations) or one node (segments, top errors); exit code 1 when a workflow "
        "degrades or has recommendations",
    )
    analytics.add_argument("workflow_id", nargs="?", help="One workflow (default: every one)")
    analytics.add_argument("--node", help="One node of the workflow: its segments and errors")
    analytics.add_argument("--store", required=True, help="The status store with the runs")
    analytics.add_argument(
        "--last",
        default="200",
        help="Runs for the history, node analysis and recommendations: a number or all "
        "(default 200; KPIs and trends use the last 50)",
    )
    args = parser.parse_args(argv)
    if args.command == "analytics":
        _analytics(parser, args)
        return
    if args.command == "assets":
        _assets(parser, args)
        return
    if args.command == "store":
        _copy_store(parser, args)
        return

    if args.command == "mcp":
        # A studio serving the same store runs the schedules
        _serve_mcp(parser, _studio_app(parser, args, schedule_interval_seconds=None), args)
        return
    app = _studio_app(parser, args)
    import uvicorn

    print(f"Workflow Studio on http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port)


def _add_studio_options(parser: argparse.ArgumentParser) -> None:
    """The studio's options, which ``studio`` and ``mcp`` share."""
    parser.add_argument(
        "--store",
        help="Status store a WorkflowStatusLogger writes to: a TinyDB .json file, or SQLite "
        "(a .sqlite file or sqlite:///path), created if missing; default: the settings' store",
    )
    parser.add_argument(
        "--workflows", type=Path, help="Directory with workflow definitions, to draw run graphs"
    )
    parser.add_argument(
        "--schemas",
        action="append",
        type=Path,
        metavar="DIR",
        help="Your schema directory, searched before the bundled schemas (repeatable)",
    )
    parser.add_argument(
        "--prompts",
        action="append",
        type=Path,
        metavar="DIR",
        help="Your prompt directory, searched before the bundled prompts (repeatable)",
    )
    parser.add_argument(
        "--assets",
        choices=("files", "store"),
        help="Where your workflows, schemas and prompts live: 'files' (the directories above; "
        "default) or 'store' (in --store, every save a new version)",
    )
    parser.add_argument(
        "--base-url",
        metavar="URL",
        help="OpenAI-compatible endpoint for runs started in the studio (API key: the "
        "variable api_key_env names in the settings, OPENAI_API_KEY by default); without it "
        "only dry runs can be started",
    )
    parser.add_argument(
        "--model", help="Model for task nodes that choose none (the engine's default_model)"
    )
    parser.add_argument(
        "--mcp",
        type=Path,
        metavar="FILE",
        help="mcp.json with the MCP servers runs started in the studio may use; calls to "
        "side-effecting tools wait for approval in the Inbox",
    )
    parser.add_argument(
        "--model-registry",
        metavar="FILE",
        help="Model registry (see populate_model_registry.py) the prebuilt 'Build a workflow' "
        "chooses models from; without it, only --model, assumed to call no tools",
    )
    parser.add_argument(
        "--settings",
        type=Path,
        metavar="FILE",
        help="Settings file the Settings page edits (default: studio.json beside --store, "
        "else in the current directory, else ~/.agent-framework/studio.json, created with "
        "a SQLite store that keeps the assets too); "
        "the flags above override it until the next save there",
    )


def _studio_app(parser: argparse.ArgumentParser, args: argparse.Namespace, **options: Any) -> Any:
    """The studio app for the studio options (``create_app()`` with ``options``)."""
    from .core.nosql_engine import store_file, store_problem

    if args.store is not None and (problem := store_problem(args.store, creatable=True)):
        parser.error(
            f"no status store at {args.store}"
            if problem.startswith("no file")
            else f"status store: {problem}"
        )
    if args.workflows is not None and not args.workflows.is_dir():
        parser.error(f"no workflows directory at {args.workflows}")
    for option, directories in (("--schemas", args.schemas), ("--prompts", args.prompts)):
        for directory in directories or []:
            if not directory.is_dir():
                parser.error(f"no {option} directory at {directory}")
    if args.mcp is not None and not args.mcp.is_file():
        parser.error(f"no MCP configuration at {args.mcp}")
    if args.model_registry is not None and store_problem(args.model_registry):
        parser.error(f"no model registry at {store_file(args.model_registry)}")
    try:
        import uvicorn  # noqa: F401  (serves the studio, and the MCP server over HTTP)

        from .studio import create_app
        from .studio.settings import SETTINGS_FILE, SettingsError, home_settings
    except ImportError as e:
        extra = "studio" if args.command == "studio" else "mcp"
        parser.exit(1, f'{e}\nThis command needs: pip install "agent-framework[{extra}]"\n')
    if args.settings:
        settings_path = args.settings
    elif args.store:
        settings_path = Path(store_file(args.store)).parent / SETTINGS_FILE
    elif Path(SETTINGS_FILE).is_file():
        settings_path = Path(SETTINGS_FILE)
    else:
        settings_path = home_settings()
    try:
        app = create_app(
            args.store,
            args.workflows,
            args.schemas,
            args.prompts,
            None,
            args.model,
            args.mcp,
            args.model_registry,
            base_url=args.base_url,
            assets=args.assets,
            settings_path=settings_path,
            **options,
        )
    except SettingsError as e:
        parser.error(f"settings: {e}")
    return app


def _serve_mcp(parser: argparse.ArgumentParser, app: Any, args: argparse.Namespace) -> None:
    """``mcp``: the MCP server for the studio app, over stdio or streamable HTTP."""
    try:
        from .mcp_server import build_server
    except ImportError as e:
        parser.exit(1, f'{e}\nThis command needs: pip install "agent-framework[mcp]"\n')
    server = build_server(app)
    if args.http:
        server.run("streamable-http", host=args.host, port=args.port)
    else:
        server.run("stdio")


def _analytics(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """``analytics``: JSON on stdout; exit code 1 when something degrades or is recommended."""
    import json
    import sys

    from .core.analytics import (
        analytics_overview,
        node_analysis,
        workflow_analytics,
        workflow_history,
    )
    from .core.nosql_engine import open_store, store_problem
    from .core.recommendations import recommendation_item, recommendations, without_dismissed
    from .core.status_logger import WorkflowStatusLogger

    if args.last != "all" and not (args.last.isdigit() and int(args.last) >= 1):
        parser.error("--last must be a whole number from 1, or all")
    if args.node and not args.workflow_id:
        parser.error("--node needs a workflow_id")
    if problem := store_problem(args.store):
        parser.error(f"status store: {problem}")
    last = None if args.last == "all" else int(args.last)

    def degrading(kpis: dict) -> bool:
        trends = kpis["workflow"]["trend"] + [t for n in kpis["nodes"].values() for t in n["trend"]]
        return any(t["direction"] == "worse" for t in trends)

    with open_store(args.store, auto_create_dir=False) as store:
        status = WorkflowStatusLogger(store=store)

        def shown(workflow_id: str) -> list:
            item = recommendation_item(status, workflow_id) or {}
            return without_dismissed(
                recommendations(status, workflow_id, last=last), item.get("dismissed") or {}
            )

        if not args.workflow_id:
            rows = analytics_overview(status)
            for row in rows:
                row["recommendations"] = len(shown(row["workflow_id"]))
            result: dict = {"workflows": rows}
            alarm = any(
                r["degrading_nodes"]
                or r["recommendations"]
                or any(t["direction"] == "worse" for t in r["trend"])
                for r in rows
            )
        else:
            kpis = workflow_analytics(status, args.workflow_id)
            found = shown(args.workflow_id)
            if args.node:
                result = node_analysis(status, args.workflow_id, args.node, last=last)
                node = kpis["nodes"].get(args.node, {"trend": []})
                result["recommendations"] = [r for r in found if r["node_id"] == args.node]
                result["trend"] = node["trend"]
                alarm = bool(result["recommendations"]) or any(
                    t["direction"] == "worse" for t in node["trend"]
                )
            else:
                result = {
                    "workflow_id": args.workflow_id,
                    "kpis": kpis,
                    "history": workflow_history(status, args.workflow_id, last=last),
                    "recommendations": found,
                }
                alarm = bool(found) or degrading(kpis)
    json.dump(result, sys.stdout, indent=2, default=str)
    sys.stdout.write("\n")
    sys.exit(1 if alarm else 0)


def _copy_store(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """``store copy``: every collection of one store into another, empty one."""
    from .core.nosql_engine import (
        StoreNotEmpty,
        copy_store,
        open_store,
        store_file,
        store_problem,
    )

    if problem := store_problem(args.source):
        parser.error(f"source: {problem}")
    if problem := store_problem(args.target, creatable=True):
        parser.error(f"target: {problem}")
    if Path(store_file(args.source)).resolve() == Path(store_file(args.target)).resolve():
        parser.error("source and target are the same store")
    with open_store(args.source, auto_create_dir=False) as source:
        with open_store(args.target, auto_create_dir=False) as target:
            try:
                copied = copy_store(source, target)
            except StoreNotEmpty as e:
                parser.error(str(e))
    total = sum(copied.values())
    detail = ", ".join(f"{n} {c}" for c, n in sorted(copied.items()))
    print(f"Copied {total} documents to {args.target}" + (f": {detail}" if detail else ""))


def _assets(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """``assets import`` and ``assets export``."""
    from .core.assets import DirectoryAssets, StoreAssets, copy_assets
    from .core.nosql_engine import open_store, store_problem

    if problem := store_problem(args.store, creatable=args.action == "import"):
        parser.error(f"store: {problem}")
    kinds = {"workflow": "workflows", "schema": "schemas", "prompt": "prompts"}
    if args.action == "import":
        directories = {k: getattr(args, d) for k, d in kinds.items() if getattr(args, d)}
        if not directories:
            parser.error("give at least one of --workflows, --schemas, --prompts")
        for directory in directories.values():
            if not directory.is_dir():
                parser.error(f"no directory at {directory}")
        with open_store(args.store) as store:
            copied = copy_assets(
                DirectoryAssets(directories, read_only=True), StoreAssets(store), list(directories)
            )
    else:
        directories = {k: args.directory / d for k, d in kinds.items()}
        with open_store(args.store, auto_create_dir=False) as store:
            copied = copy_assets(StoreAssets(store), DirectoryAssets(directories))
    verb = "Imported" if args.action == "import" else "Exported"
    print(f"{verb} " + ", ".join(f"{n} {kinds[k]}" for k, n in copied.items()))


if __name__ == "__main__":
    main()
