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
agent-framework mcp --server http://127.0.0.1:8765       # MCP server calling a running studio
agent-framework analytics --store ./data/status.json            # every workflow (JSON)
agent-framework analytics feedback_pipeline --store ./data/status.json --last all
agent-framework analytics feedback_pipeline --node classify --store ./data/status.json
agent-framework workflows list --settings ./studio.json          # every Client operation:
agent-framework runs start flow.json --input input.json --dry-run  # workflows, schemas, runs,
agent-framework escalations claim ESC_ID --responder ann --json   # build, escalations, ...
agent-framework schedules list --server http://127.0.0.1:8765    # against a running studio
agent-framework worker --store status.db                          # execute queued runs
"""

import argparse
from functools import partial
from pathlib import Path
from typing import Any, Callable, List, Optional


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
    studio.add_argument(
        "--no-worker",
        action="store_true",
        help="Don't execute runs in this process: they wait for agent-framework worker",
    )
    worker = commands.add_parser(
        "worker",
        help="Execute queued runs of the studio's store (SQLite to share it between processes)",
    )
    _add_studio_options(worker)
    worker.add_argument(
        "--lease-seconds",
        type=float,
        default=30.0,
        help="How long a claimed run stays this worker's without renewal; if the worker "
        "dies, another starts the run over after that (default: 30)",
    )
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
    _add_server_option(mcp)
    assets = commands.add_parser(
        "assets", help="Copy workflows, schemas and prompts between directories and a store"
    )
    actions = assets.add_subparsers(dest="action", required=True)
    importing = actions.add_parser(
        "import", help="Save the files of the directories given in the store, as new versions"
    )
    importing.add_argument(
        "store",
        nargs="?",
        help="The store (TinyDB .json, .sqlite or sqlite:///path); not with --server",
    )
    for kind in ("workflows", "schemas", "prompts"):
        importing.add_argument(f"--{kind}", type=Path, metavar="DIR", help=f"Your {kind}")
    importing.add_argument("--author", help="Record this author on the new versions")
    importing.add_argument("--dry-run", action="store_true", help="Count, but save nothing")
    _add_server_option(importing, _ON_SERVER)
    exporting = actions.add_parser(
        "export",
        help="Write the latest version of every stored asset to DIR/workflows, DIR/schemas and "
        "DIR/prompts (replacing files of the same path)",
    )
    exporting.add_argument("store", nargs="?", help="The store to export; not with --server")
    exporting.add_argument("directory", type=Path, help="Where to write the files")
    exporting.add_argument(
        "--dry-run", action="store_true", help="Count and list the files it would replace"
    )
    _add_server_option(exporting, _ON_SERVER)
    store = commands.add_parser("store", help="Move a project's data to another store")
    store_actions = store.add_subparsers(dest="action", required=True)
    copying = store_actions.add_parser(
        "copy",
        help="Copy everything (runs, Inbox items, logs, assets with every revision, ...) to an "
        "empty store, e.g. from TinyDB to SQLite; the source is left as it is",
    )
    copying.add_argument(
        "source",
        nargs="?",
        help="The store to copy (TinyDB .json, .sqlite or sqlite:///path); not with --server",
    )
    copying.add_argument("target", help="The new store: empty or missing (created)")
    copying.add_argument("--dry-run", action="store_true", help="Count, but copy nothing")
    _add_server_option(copying, _ON_SERVER)
    analytics = commands.add_parser(
        "analytics",
        help="Workflow analytics as JSON: every workflow, one workflow (KPIs, history, "
        "recommendations) or one node (segments, top errors); exit code 1 when a workflow "
        "degrades or has recommendations",
    )
    analytics.add_argument("workflow_id", nargs="?", help="One workflow (default: every one)")
    analytics.add_argument("--node", help="One node of the workflow: its segments and errors")
    analytics.add_argument(
        "--store", help="The status store with the runs (required without --server)"
    )
    _add_server_option(analytics)
    analytics.add_argument(
        "--last",
        default="200",
        help="Runs for the history, node analysis and recommendations: a number or all "
        "(default 200; KPIs and trends use the last 50)",
    )
    analytics.add_argument(
        "--settings",
        type=Path,
        help="Studio settings whose analytics options apply (default: the studio.json "
        "next to the store, if any)",
    )
    from .interfaces.commands import add_commands

    common = argparse.ArgumentParser(add_help=False)
    _add_studio_options(common)
    _add_server_option(common)
    common.add_argument("--json", action="store_true", help="Print the API's JSON body")
    add_commands(commands, common)
    args = parser.parse_args(argv)
    if getattr(args, "client_command", None):
        _client_command(parser, args)
        return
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
        _serve_mcp(parser, args)
        return
    if args.command == "worker":
        _serve_worker(parser, args)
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


_ON_SERVER = (
    "Call a running studio at URL instead: it copies its own store, and paths are on the "
    "server, relative to its project"
)


def _add_server_option(parser: argparse.ArgumentParser, helptext: Optional[str] = None) -> None:
    parser.add_argument(
        "--server",
        metavar="URL",
        help=helptext
        or "Call a running studio at URL (e.g. http://127.0.0.1:8765) instead of working "
        "in-process; the studio options are then ignored",
    )


def _client(parser: argparse.ArgumentParser, args: argparse.Namespace) -> Any:
    """An ``HttpClient`` for ``--server``, else a ``LocalClient`` on the studio options."""
    from .interfaces.client import HttpClient, LocalClient

    if args.server:
        return HttpClient(args.server)
    from .application.context import AppContext

    return LocalClient(_from_studio_options(parser, args, AppContext.from_settings))


def _client_command(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """A command of :mod:`agent_framework.interfaces.commands` on the chosen client."""
    from .interfaces.commands import run

    client = _client(parser, args)
    try:
        run(client, args, local=not args.server)
    finally:
        client.close()


def _studio_app(parser: argparse.ArgumentParser, args: argparse.Namespace) -> Any:
    """The studio app for the studio options (``create_app()``)."""
    try:
        import uvicorn  # noqa: F401  (serves the studio)

        from .studio import create_app
    except ImportError as e:
        parser.exit(1, f'{e}\nThis command needs: pip install "agent-framework[studio]"\n')
    return _from_studio_options(parser, args, partial(create_app, run_worker=not args.no_worker))


def _serve_worker(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Run a worker on the studio options' store until interrupted.

    On Ctrl-C its running jobs go back to the queue: another worker starts them over.
    """
    from .application.context import AppContext

    ctx = _from_studio_options(parser, args, AppContext.from_settings)
    worker = ctx.worker(lease_seconds=args.lease_seconds)
    print(f"Worker {worker.name} on {ctx.store}", flush=True)
    try:
        while worker.is_alive():
            worker.join(1.0)
    except KeyboardInterrupt:
        worker.stop(release=True)


def _from_studio_options(
    parser: argparse.ArgumentParser, args: argparse.Namespace, factory: Callable[..., Any]
) -> Any:
    """``factory`` (``create_app`` or ``AppContext.from_settings``) for the studio options."""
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
    from .application.project_settings import SETTINGS_FILE, SettingsError, home_settings

    if args.settings:
        settings_path = args.settings
    elif args.store:
        settings_path = Path(store_file(args.store)).parent / SETTINGS_FILE
    elif Path(SETTINGS_FILE).is_file():
        settings_path = Path(SETTINGS_FILE)
    else:
        settings_path = home_settings()
    try:
        return factory(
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
        )
    except SettingsError as e:
        parser.error(f"settings: {e}")


def _serve_mcp(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """``mcp``: the MCP server over stdio or streamable HTTP.

    Its client is an ``AsyncLocalClient`` on the studio options (it runs no schedules:
    a studio serving the same store does), or with ``--server`` an ``AsyncHttpClient``;
    it is closed on the server's event loop when the server stops.
    """
    try:
        import anyio

        from .mcp_server import build_server
    except ImportError as e:
        parser.exit(1, f'{e}\nThis command needs: pip install "agent-framework[mcp]"\n')
    from .interfaces.client import AsyncHttpClient, AsyncLocalClient

    client: Any
    if args.server:
        client = AsyncHttpClient(args.server)
    else:
        from .application.context import AppContext

        client = AsyncLocalClient(_from_studio_options(parser, args, AppContext.from_settings))

    async def serve() -> None:
        async with client:
            server = build_server(client)
            if args.http:
                await server.run_streamable_http_async(host=args.host, port=args.port)
            else:
                await server.run_stdio_async()

    anyio.run(serve)


def _analytics(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """``analytics``: JSON on stdout; exit code 1 when something degrades or is recommended.

    The results come from the client (``LocalClient`` on ``--store``, or
    ``HttpClient`` for ``--server``), with the settings' analytics options.
    """
    import json
    import sys

    from .core.nosql_engine import store_file, store_problem

    if args.last != "all" and not (args.last.isdigit() and int(args.last) >= 1):
        parser.error("--last must be a whole number from 1, or all")
    if args.node and not args.workflow_id:
        parser.error("--node needs a workflow_id")
    last = None if args.last == "all" else int(args.last)
    from .interfaces.client import Client, HttpClient, LocalClient

    client: Client
    if args.server:
        client = HttpClient(args.server)
    else:
        if args.store is None:
            parser.error("--store is required without --server")
        if problem := store_problem(args.store):
            parser.error(f"status store: {problem}")
        if args.settings is not None and not args.settings.is_file():
            parser.error(f"no settings file at {args.settings}")
        from .application.context import AppContext
        from .application.project_settings import SETTINGS_FILE, SettingsError

        settings_path = args.settings or Path(store_file(args.store)).parent / SETTINGS_FILE
        try:
            client = LocalClient(
                AppContext.from_settings(
                    args.store, settings_path=settings_path if settings_path.is_file() else None
                )
            )
        except SettingsError as e:
            parser.error(f"settings: {e}")

    from .application.errors import ApplicationError
    from .interfaces.commands import fail

    def degrading(kpis: dict) -> bool:
        trends = kpis["workflow"]["trend"] + [t for n in kpis["nodes"].values() for t in n["trend"]]
        return any(t["direction"] == "worse" for t in trends)

    try:
        if not args.workflow_id:
            result = client.analytics_overview()
            alarm = any(
                r["degrading_nodes"]
                or r["recommendations"]
                or any(t["direction"] == "worse" for t in r["trend"])
                for r in result["workflows"]
            )
        else:
            kpis = client.workflow_analytics(args.workflow_id)
            found = client.workflow_recommendations(args.workflow_id, last)["recommendations"]
            if args.node:
                result = client.node_analysis(args.workflow_id, args.node, last)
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
                    "history": client.workflow_history(args.workflow_id, last),
                    "recommendations": found,
                }
                alarm = bool(found) or degrading(kpis)
    except ApplicationError as e:
        fail(e)
    finally:
        client.close()
    json.dump(result, sys.stdout, indent=2, default=str)
    sys.stdout.write("\n")
    sys.exit(1 if alarm else 0)


class _Store:
    """One store, without settings: the context of the store-only commands."""

    def __init__(self, location: str, auto_create_dir: bool = False):
        self.root, self.store, self._auto_create_dir = Path.cwd(), location, auto_create_dir
        self._engine: Any = None

    def run_store(self) -> Any:
        from .core.nosql_engine import open_store

        if self._engine is None:
            self._engine = open_store(self.store, auto_create_dir=self._auto_create_dir)
        return self._engine

    def close(self) -> None:
        if self._engine is not None:
            self._engine.close()


def _store_client(
    parser: argparse.ArgumentParser, args: argparse.Namespace, location: Optional[str], what: str
) -> Any:
    """``store``/``assets`` commands: an ``HttpClient`` for ``--server``, else a
    ``LocalClient`` on the store at ``location`` alone (no settings)."""
    from .interfaces.client import HttpClient, LocalClient

    if args.server:
        if location is not None:
            parser.error(f"give either {what} or --server")
        return HttpClient(args.server)
    if location is None:
        parser.error(f"give {what} or --server")
    ctx: Any = _Store(location, auto_create_dir=args.action == "import")
    return LocalClient(ctx)


def _copy_store(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """``store copy``: every collection of one store (or the ``--server``'s) into another,
    empty one."""
    from .application.errors import ApplicationError
    from .core.nosql_engine import store_file, store_problem
    from .interfaces.commands import fail

    client = _store_client(parser, args, args.source, "the source store")
    try:
        if not args.server:
            if problem := store_problem(args.source):
                parser.error(f"source: {problem}")
            if problem := store_problem(args.target, creatable=True):
                parser.error(f"target: {problem}")
            if Path(store_file(args.source)).resolve() == Path(store_file(args.target)).resolve():
                parser.error("source and target are the same store")
        copied = client.copy_store(args.target, dry_run=args.dry_run)["copied"]
    except ApplicationError as e:
        fail(e)
    finally:
        client.close()
    total = sum(copied.values())
    detail = ", ".join(f"{n} {c}" for c, n in sorted(copied.items()))
    verb = "Would copy" if args.dry_run else "Copied"
    print(f"{verb} {total} documents to {args.target}" + (f": {detail}" if detail else ""))


def _assets(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """``assets import`` and ``assets export``, on a store or the ``--server``'s."""
    from .application.assets import KINDS
    from .application.errors import ApplicationError
    from .core.nosql_engine import store_problem
    from .interfaces.commands import fail

    importing = args.action == "import"
    client = _store_client(parser, args, args.store, "a store")
    try:
        if not args.server and (problem := store_problem(args.store, creatable=importing)):
            parser.error(f"store: {problem}")
        if importing:
            directories = {k: getattr(args, d) for k, d in KINDS.items() if getattr(args, d)}
            if not directories:
                parser.error("give at least one of --workflows, --schemas, --prompts")
            for directory in directories.values():
                if not args.server and not directory.is_dir():
                    parser.error(f"no directory at {directory}")
            author = args.author
        else:
            directories = {k: args.directory / d for k, d in KINDS.items()}
            author = None
        folders = {d: str(directories[k]) for k, d in KINDS.items() if k in directories}
        result = client.copy_assets(
            args.action,
            **folders,
            dry_run=args.dry_run,
            author=author,
            kinds=list(directories),
        )
    except ApplicationError as e:
        fail(e)
    finally:
        client.close()
    verb = f"Would {args.action}" if args.dry_run else ("Imported" if importing else "Exported")
    print(f"{verb} " + ", ".join(f"{n} {KINDS[k]}" for k, n in result["copied"].items()))
    for path in result["replaced"]:
        print(f"Would replace {path}")


if __name__ == "__main__":
    main()
