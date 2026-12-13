"""The ``agent-framework`` command.

agent-framework studio --store ./data/status.json --workflows ./workflows
"""

import argparse
from pathlib import Path
from typing import List, Optional


def main(argv: Optional[List[str]] = None) -> None:
    """Parse the command line and run the chosen command."""
    parser = argparse.ArgumentParser(prog="agent-framework")
    commands = parser.add_subparsers(dest="command", required=True)
    studio = commands.add_parser(
        "studio", help="Serve the Workflow Studio, a read-only web view of recorded runs"
    )
    studio.add_argument(
        "--store", required=True, type=Path, help="TinyDB file a WorkflowStatusLogger writes to"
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
    studio.add_argument("--host", default="127.0.0.1", help="Address to bind (default: 127.0.0.1)")
    studio.add_argument("--port", type=int, default=8765, help="Port (default: 8765)")
    args = parser.parse_args(argv)

    if not args.store.is_file():
        parser.error(f"no status store at {args.store}")
    if args.workflows is not None and not args.workflows.is_dir():
        parser.error(f"no workflows directory at {args.workflows}")
    for option, directories in (("--schemas", args.schemas), ("--prompts", args.prompts)):
        for directory in directories or []:
            if not directory.is_dir():
                parser.error(f"no {option} directory at {directory}")
    try:
        import uvicorn

        from .studio import create_app
    except ImportError as e:
        parser.exit(1, f'{e}\nThe studio needs: pip install "agent-framework[studio]"\n')
    print(f"Workflow Studio on http://{args.host}:{args.port}")
    app = create_app(args.store, args.workflows, args.schemas, args.prompts)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
