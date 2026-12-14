"""The ``agent-framework`` command.

agent-framework studio --store ./data/status.json --workflows ./workflows
agent-framework studio --store ./data/status.json --workflows ./workflows \
    --base-url http://localhost:8000/v1 --model Qwen/Qwen2.5-7B-Instruct
agent-framework studio --store sqlite:///data/status.sqlite  # created if missing
agent-framework studio --settings ./studio.json  # with "store" set in it
"""

import argparse
from pathlib import Path
from typing import List, Optional


def main(argv: Optional[List[str]] = None) -> None:
    """Parse the command line and run the chosen command."""
    parser = argparse.ArgumentParser(prog="agent-framework")
    commands = parser.add_subparsers(dest="command", required=True)
    studio = commands.add_parser(
        "studio", help="Serve the Workflow Studio, a web view of workflows and their runs"
    )
    studio.add_argument(
        "--store",
        help="Status store a WorkflowStatusLogger writes to: a TinyDB .json file, or SQLite "
        "(a .sqlite file or sqlite:///path, created if missing); default: the settings' store",
    )
    studio.add_argument(
        "--workflows", type=Path, help="Directory with workflow definitions, to draw run graphs"
    )
    studio.add_argument(
        "--schemas",
        action="append",
        type=Path,
        metavar="DIR",
        help="Your schema directory, searched before the bundled schemas (repeatable)",
    )
    studio.add_argument(
        "--prompts",
        action="append",
        type=Path,
        metavar="DIR",
        help="Your prompt directory, searched before the bundled prompts (repeatable)",
    )
    studio.add_argument(
        "--base-url",
        metavar="URL",
        help="OpenAI-compatible endpoint for runs started in the studio (API key: the "
        "variable api_key_env names in the settings, OPENAI_API_KEY by default); without it "
        "only dry runs can be started",
    )
    studio.add_argument(
        "--model", help="Model for task nodes that choose none (the engine's default_model)"
    )
    studio.add_argument(
        "--mcp",
        type=Path,
        metavar="FILE",
        help="mcp.json with the MCP servers runs started in the studio may use; calls to "
        "side-effecting tools wait for approval in the Inbox",
    )
    studio.add_argument(
        "--model-registry",
        metavar="FILE",
        help="Model registry (see populate_model_registry.py) the prebuilt 'Build a workflow' "
        "chooses models from; without it, only --model, assumed to call no tools",
    )
    studio.add_argument(
        "--settings",
        type=Path,
        metavar="FILE",
        help="Settings file the Settings page edits (default: studio.json beside --store, "
        "else in the current directory); "
        "the flags above override it until the next save there",
    )
    studio.add_argument("--host", default="127.0.0.1", help="Address to bind (default: 127.0.0.1)")
    studio.add_argument("--port", type=int, default=8765, help="Port (default: 8765)")
    args = parser.parse_args(argv)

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
        import uvicorn

        from .studio import create_app
        from .studio.settings import SETTINGS_FILE, SettingsError
    except ImportError as e:
        parser.exit(1, f'{e}\nThe studio needs: pip install "agent-framework[studio]"\n')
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
            settings_path=args.settings
            or (Path(store_file(args.store)).parent if args.store else Path()) / SETTINGS_FILE,
        )
    except SettingsError as e:
        parser.error(f"settings: {e}")
    print(f"Workflow Studio on http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
