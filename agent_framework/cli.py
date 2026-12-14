"""The ``agent-framework`` command.

agent-framework studio --store ./data/status.json --workflows ./workflows
agent-framework studio --store ./data/status.json --workflows ./workflows \
    --base-url http://localhost:8000/v1 --model Qwen/Qwen2.5-7B-Instruct
"""

import argparse
import os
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
    studio.add_argument(
        "--base-url",
        metavar="URL",
        help="OpenAI-compatible endpoint for runs started in the studio (API key: the "
        "OPENAI_API_KEY environment variable); without it only dry runs can be started",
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
        type=Path,
        metavar="FILE",
        help="Model registry (see populate_model_registry.py) the prebuilt 'Build a workflow' "
        "chooses models from; without it, only --model, assumed to call no tools",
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
    if args.mcp is not None and not args.mcp.is_file():
        parser.error(f"no MCP configuration at {args.mcp}")
    if args.model_registry is not None and not args.model_registry.is_file():
        parser.error(f"no model registry at {args.model_registry}")
    if args.model and not args.base_url:
        parser.error("--model needs --base-url")
    try:
        import uvicorn

        from .studio import create_app
    except ImportError as e:
        parser.exit(1, f'{e}\nThe studio needs: pip install "agent-framework[studio]"\n')
    print(f"Workflow Studio on http://{args.host}:{args.port}")
    llm_client = None
    if args.base_url:
        from openai import OpenAI

        api_key = os.environ.get("OPENAI_API_KEY") or "not-needed"
        llm_client = OpenAI(base_url=args.base_url, api_key=api_key)
    app = create_app(
        args.store,
        args.workflows,
        args.schemas,
        args.prompts,
        llm_client,
        args.model,
        args.mcp,
        args.model_registry,
    )
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
