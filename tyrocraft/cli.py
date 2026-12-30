"""The ``tyrocraft`` command.

tyrocraft studio --store ./data/status.sqlite --workflows ./workflows
tyrocraft studio --store ./data/status.sqlite --workflows ./workflows \
    --base-url http://localhost:8000/v1 --model Qwen/Qwen2.5-7B-Instruct
tyrocraft studio --settings ./studio.json  # with "store" set in it
tyrocraft studio --store sqlite:///data/project.sqlite --assets store
tyrocraft assets import sqlite:///data/project.sqlite --workflows ./workflows \
    --schemas ./schemas --prompts ./prompts
tyrocraft assets export sqlite:///data/project.sqlite ./exported
tyrocraft assets export ./exported --settings ./studio.json  # the project's store
tyrocraft store copy ./data/status.json sqlite:///data/status.sqlite
tyrocraft store copy sqlite:///data/status.sqlite --settings ./studio.json
tyrocraft mcp --settings ./studio.json            # MCP server over stdio
tyrocraft mcp --store ./data/status.sqlite --http --port 8766
tyrocraft mcp --server http://127.0.0.1:8765       # MCP server calling a running studio
tyrocraft analytics --store ./data/status.sqlite            # every workflow (JSON)
tyrocraft analytics feedback_pipeline --store ./data/status.sqlite --last all
tyrocraft analytics feedback_pipeline --node classify --store ./data/status.sqlite
tyrocraft workflows list --settings ./studio.json          # every Client operation:
tyrocraft runs start flow.json --input input.json --dry-run  # workflows, schemas, runs,
tyrocraft escalations claim ESC_ID --responder ann --json   # build, escalations, ...
tyrocraft schedules list --server http://127.0.0.1:8765    # against a running studio
tyrocraft worker --store status.sqlite                      # execute queued runs
"""

import argparse
import asyncio
import json
import os
import queue
import secrets
import shlex
import signal
import socket
import sqlite3
import sys
import textwrap
import threading
import time
from contextlib import contextmanager, suppress
from datetime import timedelta
from difflib import get_close_matches
from functools import partial
from pathlib import Path
from queue import Empty, SimpleQueue
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence
from urllib.parse import urlsplit

#: Not from PyPI: tyrocraft there is another project
NEEDS_STUDIO = 'This command needs the studio extra: pip install -e ".[studio]" in a checkout'


def main(argv: Optional[List[str]] = None) -> None:
    """Parse the command line and run the chosen command."""
    parser = build_parser()
    args = parser.parse_args(argv)
    from .core.sqlcipher_engine import ask_with

    ask_with(_ask_in_terminal if _at_terminal() else None)
    _run(parser, args)


def _positive_int(value: str) -> int:
    """An argument that must be a whole number from 1."""
    if not value.isdecimal() or int(value) < 1:
        raise argparse.ArgumentTypeError(f"must be a whole number from 1, not {value!r}")
    return int(value)


class _Version(argparse.Action):
    """``--version``: the version, and where it is installed (another project has the name too)."""

    def __call__(self, parser: argparse.ArgumentParser, *_: Any) -> None:
        from . import __version__

        print(f"{parser.prog} {__version__} ({Path(__file__).resolve().parent})")
        parser.exit(0)


class _Parser(argparse.ArgumentParser):
    """Names the closest commands instead of listing all of them."""

    def _check_value(self, action: argparse.Action, value: Any) -> None:
        if isinstance(action, argparse._SubParsersAction) and value not in action.choices:
            close = get_close_matches(str(value), list(action.choices), n=3, cutoff=0.6)
            hint = f"did you mean {' or '.join(close)}?" if close else f"see {self.prog} --help"
            raise argparse.ArgumentError(None, f"there is no command '{value}': {hint}")
        super()._check_value(action, value)


def build_parser() -> argparse.ArgumentParser:
    """The ``tyrocraft`` parser with every command (the CLI reference is generated from it)."""
    parser = _Parser(prog="tyrocraft", formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--version", action=_Version, nargs=0, help="Print the version and where it is installed"
    )
    commands = parser.add_subparsers(
        dest="command", required=True, metavar="COMMAND", help=argparse.SUPPRESS
    )
    studio = commands.add_parser(
        "studio", help="Serve the Workflow Studio, a web view of workflows and their runs"
    )
    _add_studio_options(studio)
    studio.add_argument("--host", default="127.0.0.1", help="Address to bind (default: 127.0.0.1)")
    studio.add_argument("--port", type=int, default=8765, help="Port (default: 8765)")
    studio.add_argument(
        "--no-browser", action="store_true", help="Print the login link, but open no browser"
    )
    studio.add_argument(
        "--no-login",
        action="store_true",
        help="Ask nobody to log in: whoever uses this machine may do everything. Only on an address "
        "of this machine, without --allowed-host",
    )
    studio.add_argument(
        "--trusted-proxy",
        action="append",
        default=[],
        metavar="ADDRESS",
        help="IP address of a proxy that logs people in and passes their name in --user-header "
        "(repeatable)",
    )
    studio.add_argument(
        "--user-header",
        metavar="NAME",
        help="The header with the name of who is logged in, e.g. Remote-User; only accepted from "
        "--trusted-proxy",
    )
    _add_allowed_host(studio)
    _add_no_worker(studio)
    _add_max_server_jobs(studio)
    worker = commands.add_parser(
        "worker",
        help="Execute queued runs of the studio's store (SQLite to share it between processes)",
    )
    _add_studio_options(worker)
    _add_group(worker)
    worker.add_argument(
        "--lease-seconds",
        type=float,
        default=30.0,
        help="How long a claimed run stays this worker's without renewal; if the worker "
        "dies, another starts the run over after that (default: 30)",
    )
    worker.add_argument(
        "--max-jobs",
        type=_positive_int,
        metavar="N",
        help="Most runs to execute at a time; runs waiting for a person don't count "
        "(default: the setting max_jobs, else no limit); in each group",
    )
    _add_max_server_jobs(worker)
    mcp = commands.add_parser(
        "mcp",
        help="Serve the framework as an MCP server (stdio): list, build, save, validate and run "
        "workflows, with the studio's settings, store and runs",
    )
    _add_studio_options(mcp)
    _add_group(mcp)
    mcp.add_argument(
        "--http", action="store_true", help="Serve streamable HTTP (at /mcp) instead of stdio"
    )
    mcp.add_argument("--host", default="127.0.0.1", help="Address to bind with --http")
    mcp.add_argument("--port", type=int, default=8766, help="Port with --http (default: 8766)")
    _add_allowed_host(mcp)
    _add_no_worker(mcp)
    mcp.add_argument(
        "--no-token",
        action="store_true",
        help="With --http: serve everybody who reaches the address, without a token. "
        "Only for networks you trust",
    )
    mcp.add_argument(
        "--tools",
        metavar="SETS",
        help="Offer only these tools: run, author, improve, or several with commas (default: all)",
    )
    mcp.add_argument(
        "--read-only", action="store_true", help="Offer only tools that change nothing"
    )
    mcp.add_argument(
        "--workflow-tool",
        action="append",
        default=[],
        metavar="FILE",
        help="Offer this workflow as a tool of its own (repeatable)",
    )
    _add_server_option(mcp)
    assets = commands.add_parser(
        "assets", help="Copy workflows, schemas and prompts between directories and a store"
    )
    actions = assets.add_subparsers(dest="action", required=True)
    importing = actions.add_parser(
        "import", help="Save the files of the directories given in the store, as new versions"
    )
    importing.add_argument(
        "location",
        nargs="?",
        metavar="store",
        help="The store (a file or sqlite:///path); default: the project's",
    )
    for kind in ("workflows", "schemas", "prompts"):
        importing.add_argument(f"--{kind}", type=Path, metavar="DIR", help=f"Your {kind}")
    importing.add_argument("--author", help="Record this author on the new versions")
    importing.add_argument("--dry-run", action="store_true", help="Count, but save nothing")
    _add_store_options(importing)
    exporting = actions.add_parser(
        "export",
        help="Write the latest version of every stored asset to DIR/workflows, DIR/schemas and "
        "DIR/prompts (replacing files of the same path)",
    )
    exporting.add_argument(
        "location", nargs="?", metavar="store", help="The store to export; default: the project's"
    )
    exporting.add_argument("directory", type=Path, help="Where to write the files")
    exporting.add_argument(
        "--dry-run", action="store_true", help="Count and list the files it would replace"
    )
    _add_store_options(exporting)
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
        help="The store to copy (a file or sqlite:///path); default: the project's",
    )
    copying.add_argument("target", help="The new store: empty or missing (created)")
    copying.add_argument("--dry-run", action="store_true", help="Count, but copy nothing")
    copying.add_argument(
        "--with-groups",
        action="store_true",
        help="Copy the whole server: also its users, roles and tokens, and the project of every "
        "group. Stop the Studio and its workers first",
    )
    _add_store_options(copying)
    backing_up = store_actions.add_parser(
        "backup",
        help="Copy a SQLite store to a new file while it is in use, encrypted with the same key "
        "if it is",
    )
    backing_up.add_argument(
        "source", nargs="?", help="The store (a file or location); default: the project's"
    )
    backing_up.add_argument("target", type=Path, help="The new file")
    _add_project_choice(backing_up)
    showing = store_actions.add_parser(
        "key", help="Say where the key of this account's encrypted stores comes from"
    )
    what = showing.add_mutually_exclusive_group()
    what.add_argument("--show", action="store_true", help="Print the key itself, if it is kept")
    what.add_argument(
        "--to-keychain",
        action="store_true",
        help="Keep it in the keychain of the operating system (extra: keychain)",
    )
    what.add_argument(
        "--from-keychain", action="store_true", help="Delete it there: you are asked for it again"
    )
    init = commands.add_parser(
        "init", help="Start a project: a folder with a workflow, an example input and settings"
    )
    init.add_argument(
        "directory", nargs="?", type=Path, default=Path(), help="Where (default: this folder)"
    )
    init.add_argument(
        "--served",
        action="store_true",
        help="A project for several people instead: everything in an encrypted store, no files",
    )
    init.add_argument("--base-url", metavar="URL", help="The model server, for the settings")
    init.add_argument("--model", help="The model, for the settings (needs --base-url)")
    from .interfaces.commands import add_commands

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="Print the result as JSON")
    project = common.add_argument_group(
        "project options", "Which project to work on, and with what (default: that of this folder)"
    )
    _add_studio_options(project)
    _add_server_option(project)
    _add_group(project)
    add_commands(commands, common)
    parser.description = _overview({a.dest: a.help or "" for a in commands._choices_actions})
    return parser


def _overview(helps: Dict[str, str]) -> str:
    """The commands by what they are for (:data:`SECTIONS`), each with its help."""
    from .interfaces.command_help import SECTIONS

    column = max(map(len, helps)) + 4
    lines = ["Workflows for AI, tools and people."]
    for title, names in SECTIONS:
        lines += ["", f"{title}:"]
        for name in names:
            indent = " " * column
            text = textwrap.fill(helps[name], 100, initial_indent=indent, subsequent_indent=indent)
            lines.append(f"  {name}".ljust(column) + text[column:])
    lines += ["", "tyrocraft COMMAND --help shows a command's arguments."]
    return "\n".join(lines)


def _run(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Run the command ``args`` chose."""
    if getattr(args, "client_command", None):
        _client_command(parser, args)
        return
    if args.command == "init":
        _init(parser, args)
        return
    if args.command == "assets":
        _assets(parser, args)
        return
    if args.command == "store":
        {"copy": _copy_store, "backup": _back_up_store, "key": _show_key}[args.action](parser, args)
        return

    if args.command == "mcp":
        _serve_mcp(parser, args)
        return
    if args.command == "worker":
        _serve_worker(parser, args)
        return
    from .application.context import MCP_URL_VARIABLE
    from .interfaces.guard import ProxyLogin, is_loopback

    if args.no_login and (args.allowed_host or not is_loopback(args.host)):
        parser.error("--no-login: only on an address of this machine, and without --allowed-host")

    if args.trusted_proxy or args.user_header:
        if args.no_login:
            parser.error("--no-login: not with --trusted-proxy and --user-header")
        try:
            ProxyLogin(lambda *_: None, args.trusted_proxy, args.user_header)  # type: ignore[arg-type]
        except ValueError as e:
            parser.error(str(e))

    # Where this studio's runs find its own MCP server (the bundled mcp.json)
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(args.host, args.host)
    address = f"[{host}]" if ":" in host else host
    os.environ.setdefault(MCP_URL_VARIABLE, f"http://{address}:{args.port}/mcp")
    url = f"http://{address}:{args.port}"
    # With a trusted proxy, the address of the connection itself counts
    options: Dict[str, Any] = {"host": args.host, "port": args.port}
    if args.trusted_proxy:
        options["proxy_headers"] = False
    unlocked: List[str] = []  # the code of the link with which somebody entered the key
    from .core.nosql_engine import SQLCIPHER_SCHEME, StoreKeyError, store_file
    from .core.sqlcipher_engine import ask_with, store_key

    ask_with(partial(_ask_in_browser, args, url, options, unlocked))
    app = _studio_app(parser, args)
    if (store := app.state.ctx.store).startswith(SQLCIPHER_SCHEME):  # also if its file is missing
        try:
            store_key(store_file(store))
        except StoreKeyError as e:
            parser.error(str(e))
    ask_with(None)  # from now on, the Studio has the port
    print(f"Workflow Studio on http://{args.host}:{args.port}")
    stopped = _Stopped()
    keeper = threading.Thread(target=_keep_token, args=(app.state.ctx, url, stopped), daemon=True)

    def end_token() -> None:
        stopped.set()
        if keeper.ident is not None:  # it was started
            with suppress(KeyboardInterrupt):  # somebody doesn't want to wait
                keeper.join(END_TOKEN_SECONDS)
            if keeper.is_alive():
                _warn(f"{_MAY_WORK.format(url)}: this takes too long")

    with _cleaning_up(end_token):
        if not args.no_login:
            _show_login(parser, app.state.ctx, url, args.no_browser, *unlocked)
        started = (lambda: None) if args.no_login else keeper.start
        _serve(app, started, stopped.set, **options)


def _serve(
    app: Any, started: Callable[[], None], stopping: Callable[[], None], **options: Any
) -> None:
    """``uvicorn.run``, which calls ``started`` once it answers at its port (not if that is taken),
    and ``stopping`` as soon as a signal stops it: open connections can hold it up for
    ``STOP_SECONDS``."""
    import uvicorn

    class Server(uvicorn.Server):
        async def startup(self, sockets: Any = None) -> None:
            await super().startup(sockets)
            if self.started:
                started()

        async def shutdown(self, sockets: Any = None) -> None:
            # First the runs, which may call this server, then its requests
            await asyncio.to_thread(app.state.ctx.hand_back)
            await super().shutdown(sockets)

        def handle_exit(self, sig: int, frame: Any) -> None:
            stopping()
            app.state.stopping = True  # ends the event streams of open pages
            super().handle_exit(sig, frame)

    server = Server(uvicorn.Config(app, timeout_graceful_shutdown=STOP_SECONDS, **options))
    with suppress(KeyboardInterrupt):
        server.run()
    if not server.started:
        sys.exit(3)  # as uvicorn.run


def _ask_in_browser(
    args: argparse.Namespace, url: str, options: Dict[str, Any], unlocked: List[str], question: Any
) -> str:
    """Ask for the key of encrypted stores on a page, at the Studio's address, before it starts.
    ``unlocked`` gets the code of the link that whoever entered it came with."""
    try:
        from .studio.unlock import ask_for_key
    except ImportError as e:
        sys.exit(f"{e}\n{NEEDS_STUDIO}")
    code = secrets.token_urlsafe(32)
    link = f"{url}/#/login/{code}"
    what = "Make the key of your new project" if question.new else "Enter the key of your data"
    print(f"{what} in the browser, to start the Studio: {link}", flush=True)
    _open_browser(url, link, args.no_browser)
    key, with_code = ask_for_key(question, code, args.allowed_host, not args.no_login, **options)
    if with_code:
        unlocked.append(code)
    return key


def _show_login(
    parser: argparse.ArgumentParser, ctx: Any, url: str, no_browser: bool, code: str = ""
) -> None:
    """Log whoever starts the Studio in: open their browser with a one-time link, or print it.
    ``code``: that of the link they have open already, which logs them in now."""
    from .application.access import local_user

    try:
        user = local_user(ctx)
        if user is None:
            parser.error("a Studio with a login needs a store in a file, or --no-login")
        made, _ = ctx.access.add_link(user["user_id"], code=code or None)
    except (OSError, sqlite3.Error, ValueError) as e:  # e.g. a folder that can only be read
        parser.error(f"users can't be kept in {ctx.access.location} ({e}): make it writable")
    if code:
        return  # the page goes on to it
    link = f"{url}/#/login/{made}"
    print(f"Log in as {user['name']} (once, in the next minutes): {link}", flush=True)
    _open_browser(url, link, no_browser)


def _open_browser(url: str, link: str, no_browser: bool) -> None:
    """Open ``link`` once the server at ``url`` answers."""
    if no_browser or not (sys.stdin.isatty() and sys.stdout.isatty()):
        return  # a service, a container, a script

    def open_browser() -> None:
        import webbrowser

        for _ in range(100):  # once the Studio answers
            with suppress(OSError):
                socket.create_connection((urlsplit(url).hostname, urlsplit(url).port), 1).close()
                webbrowser.open(link)
                return
            time.sleep(0.1)

    threading.Thread(target=open_browser, daemon=True).start()


#: How often the token for commands is renewed; it is valid for longer
RENEW_TOKEN_EVERY = timedelta(hours=1)
#: How long the Studio waits at its end until the token is revoked
END_TOKEN_SECONDS = 10.0
#: How long it waits for open requests, once its runs are handed back: Docker kills it after 10
STOP_SECONDS = 3
_MAY_WORK = "The token for commands with --server {} may work for another day"


class _Stopped:
    """Whether the Studio has stopped, for the one thread that waits for it. A signal can say so
    while the one before does: a ``threading.Event`` would wait for itself then."""

    def __init__(self) -> None:
        self._said: SimpleQueue[None] = SimpleQueue()

    def set(self) -> None:
        self._said.put(None)

    def wait(self, seconds: float) -> bool:
        try:
            self._said.get(timeout=seconds)
        except Empty:
            return False
        return True


def _warn(text: str) -> None:
    with suppress(OSError):  # the terminal may be gone
        print(text, file=sys.stderr)


def _keep_token(ctx: Any, url: str, stopped: _Stopped) -> None:
    """Keep a token for the commands of whoever started the Studio, and renew it, until the Studio
    has ``stopped``: then it is removed and revoked."""
    from .application.access import now, renew_local_token, revoke_local_tokens
    from .interfaces.client.tokens import forget_token, keep_token, kept_token

    made: List[str] = []
    due, wait, said = now(), 0.0, ""
    while not stopped.wait(wait):
        wait = 60.0  # by the clock: a computer that slept for a day has an expired token
        if now() < due and (said or kept_token(url)):  # the file may be deleted meanwhile
            continue
        due = now() + RENEW_TOKEN_EVERY
        try:
            made.append(renew_local_token(ctx, url))
            keep_token(url, made[-1])
            said = ""
        except Exception as e:  # also the database's own; the next time it may work again
            before, said = said, str(e) or type(e).__name__
            if said != before:
                _warn(f"Commands with --server {url} need TYROCRAFT_TOKEN: {said}")
    for end in (partial(forget_token, url, made), partial(revoke_local_tokens, ctx, made)):
        try:
            end()
        except Exception as e:
            _warn(f"{_MAY_WORK.format(url)}: {e}")


def _init(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """``init``: a project whose first dry run succeeds as it is."""
    from .application.project_settings import (
        SETTINGS_FILE,
        StudioSettings,
        save_settings,
    )
    from .core import PREBUILT_WORKFLOWS_DIR

    root: Path = args.directory
    if args.served:
        if args.base_url or args.model:
            parser.error("--served: set the model server later, on the Settings page")
        if not _create_served(parser, root / SETTINGS_FILE):
            parser.error(f"there is a project in {root}")
        print(f"Open it in the browser:\n  tyrocraft studio --settings {root / SETTINGS_FILE}")
        return
    workflow = PREBUILT_WORKFLOWS_DIR / "templates" / "single_task_summary.json"
    text = workflow.read_text(encoding="utf-8")
    example = json.dumps(json.loads(text)["workflow_input"]["examples"][0], indent=2)
    files = {root / "workflows" / "summary.json": text, root / "input.json": f"{example}\n"}
    taken = [p for p in (root / SETTINGS_FILE, *files) if p.exists() or p.is_symlink()]
    if taken:
        parser.error(f"{', '.join(map(str, taken))} exists: choose another folder")
    settings = StudioSettings(
        store="runs.sqlite",
        workflows="workflows",
        schemas=["schemas"],
        prompts=["prompts"],
        base_url=args.base_url,
        model=args.model,
    )
    given = StudioSettings(base_url=args.base_url, model=args.model)
    if problems := given.problems(Path()):
        parser.error("; ".join(f"{name}: {why}" for name, why in problems.items()))
    try:
        for folder in ("workflows", "schemas", "prompts"):
            (root / folder).mkdir(parents=True, exist_ok=True)
        for path, content in files.items():
            path.write_text(content, encoding="utf-8")
        save_settings(root / SETTINGS_FILE, settings)  # last: with it, the project exists
    except OSError as e:
        parser.error(f"can't create the project in {root}: {e}")
    where = "" if root.resolve() == Path.cwd() else f"  cd {shlex.quote(str(root))}\n"
    print(
        f"Started a project in {root.resolve()}. Try its workflow without a model:\n{where}"
        "  tyrocraft runs start summary.json --input input.json --dry-run\n"
        "Or open it in the browser:\n  tyrocraft studio"
    )


def _add_no_worker(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--no-worker",
        action="store_true",
        help="Don't execute runs in this process: they wait for tyrocraft worker",
    )


def _add_max_server_jobs(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--max-server-jobs",
        type=_positive_int,
        metavar="N",
        help="Most runs that this process executes at a time in all groups together (default: no "
        "limit)",
    )


def _add_allowed_host(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--allowed-host",
        action="append",
        default=[],
        metavar="NAME",
        help="Host name the server may be called by, e.g. that of a reverse proxy (repeatable); "
        "localhost and IP addresses always work",
    )


def _add_studio_options(parser: argparse._ActionsContainer) -> None:
    """The studio's options, which ``studio`` and ``mcp`` share."""
    parser.add_argument(
        "--store",
        help="Status store a WorkflowStatusLogger writes to: a SQLite file (or sqlite:///path), or "
        "TinyDB if a new one ends in .json; created if missing, unless the command only reads; "
        "default: the settings' store",
    )
    parser.add_argument(
        "--workflows",
        type=Path,
        help="Directory with your workflow definitions (as the next two, it implies --assets files)",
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
        help="Where your workflows, schemas and prompts live: 'files' (the directories above) or "
        "'store' (in --store, every save a new version); default: the settings', else files",
    )
    parser.add_argument(
        "--base-url",
        metavar="URL",
        help="OpenAI-compatible endpoint for runs started in the studio (API key: the "
        "variable api_key_env names in the settings, OPENAI_API_KEY by default); without it "
        "only dry runs and workflows without task nodes can be started",
    )
    parser.add_argument(
        "--model", help="Model for task nodes that choose none (the engine's default_model)"
    )
    parser.add_argument(
        "--mcp",
        type=Path,
        metavar="FILE",
        help="mcp.json with the MCP servers runs started in the studio may use, beside the "
        "bundled ones; calls to "
        "side-effecting tools wait for approval in the Inbox",
    )
    parser.add_argument(
        "--model-registry",
        metavar="FILE",
        help="Model registry (see populate_model_registry.py) the workflow builder "
        "chooses models from, with those --base-url serves; without either, only --model, "
        "assumed to call no tools",
    )
    parser.add_argument(
        "--settings",
        type=Path,
        metavar="FILE",
        help="Settings file the Settings page edits (default: studio.json beside --store, "
        "else in the current directory, else ~/.tyrocraft/studio.json; the Studio creates a missing "
        "one, with an encrypted store that keeps the assets too); "
        "the flags above override it until the next save there",
    )


_ON_SERVER = (
    "Call a running studio at URL instead: it copies its own store, and paths are on the "
    "server, relative to its project"
)


def _add_store_options(parser: argparse.ArgumentParser) -> None:
    """``assets``/``store``: the project (``--store``, ``--settings``, as the other commands;
    not the studio's ``--workflows/--schemas/--prompts``, which ``assets import`` reads)
    or ``--server``."""
    _add_project_choice(parser)
    _add_server_option(parser, _ON_SERVER)


def _add_project_choice(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--store", help="The project's store (default: the settings' store); not with a store"
    )
    parser.add_argument(
        "--settings",
        type=Path,
        metavar="FILE",
        help="The project's settings file (found as for the other commands); not with a store",
    )
    _add_group(parser)


def _add_server_option(parser: argparse._ActionsContainer, helptext: Optional[str] = None) -> None:
    parser.add_argument(
        "--server",
        metavar="URL",
        help=helptext
        or "Call a running studio at URL (e.g. http://127.0.0.1:8765) instead of working "
        "in-process; the studio options are then ignored",
    )


def _add_group(parser: argparse._ActionsContainer) -> None:
    parser.add_argument(
        "--group",
        metavar="NAME",
        help="The group whose project to work on (default: the server's own, the group default)",
    )


def _in_group(parser: argparse.ArgumentParser, ctx: Any, group: Optional[str]) -> Any:
    """The project of the group, or ``ctx`` itself without one."""
    from .application.errors import ApplicationError, NotFound

    if group is None:
        return ctx
    try:
        return ctx.groups.open(ctx.groups.find(group))
    except NotFound:
        ctx.close()
        parser.error(f"--group: there is no group {group}")
    except ApplicationError as e:
        problem = ", ".join(ctx.groups.problems.values()) or e.message
        ctx.close()
        parser.error(f"--group {group}: {problem}")


def _client(parser: argparse.ArgumentParser, args: argparse.Namespace) -> Any:
    """An ``HttpClient`` for ``--server``, else a ``LocalClient`` on the studio options."""
    from .interfaces.client import HttpClient, LocalClient

    if args.server:
        return HttpClient(args.server, group=args.group)
    from .application.context import AppContext

    command = getattr(args, "client_command", None)
    reads = command is not None and command.reads
    ctx = _from_studio_options(parser, args, AppContext.from_settings, reads)
    ctx.own_runs = set()  # a command executes what it starts, not what others left behind
    return LocalClient(_in_group(parser, ctx, args.group))


def _client_command(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """A command of :mod:`tyrocraft.interfaces.commands` on the chosen client."""
    from .interfaces.commands import run

    if not args.server:
        _stop_on_sigterm()  # it executes the run it starts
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
        parser.exit(1, f"{e}\n{NEEDS_STUDIO}\n")
    app = _from_studio_options(
        parser,
        args,
        partial(
            create_app,
            run_worker=not args.no_worker,
            allowed_hosts=args.allowed_host,
            login=not args.no_login,
            trusted_proxies=args.trusted_proxy,
            user_header=args.user_header,
        ),
    )
    app.state.ctx.terminal_logs = True
    app.state.ctx.groups.max_jobs = args.max_server_jobs
    return app


def _stop_on_sigterm() -> None:
    """Treat SIGTERM like Ctrl-C, so that the process cleans up. Not by way of SIGINT: that is
    ignored in a process that a script started in the background."""

    def stop(*_: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)


@contextmanager
def _cleaning_up(clean_up: Callable[[], None]) -> Iterator[None]:
    """A block with ``clean_up`` at its end, also if that is SIGTERM (systemd, Docker; uvicorn
    sends it on once it has stopped) or SIGHUP (a closed terminal). They end the process as ever
    then. One that is ignored, as with nohup, stays so."""

    def clean_up_once() -> None:
        """Another signal would start it again inside itself: a closed terminal can send two."""
        for number in handled:
            signal.signal(number, signal.SIG_IGN)
        clean_up()

    def end(number: int, _: Any) -> None:
        clean_up_once()
        signal.signal(number, signal.SIG_DFL)
        signal.raise_signal(number)

    names: Sequence[str] = ("SIGTERM", "SIGHUP")
    if os.getpid() == 1 or threading.current_thread() is not threading.main_thread():
        names = ()  # they don't end the first process of a container; a thread can't handle them
    numbers = [getattr(signal, name) for name in names if hasattr(signal, name)]  # Windows
    handled = [number for number in numbers if signal.getsignal(number) == signal.SIG_DFL]
    for number in handled:
        signal.signal(number, end)
    try:
        yield
    finally:
        clean_up_once()
        for number in handled:
            signal.signal(number, signal.SIG_DFL)


def _exit_on_signals(close: Callable[[], None]) -> None:
    """End the process on SIGTERM and Ctrl-C, after ``close``. A stdio server waits for its
    client's next line in a thread that nothing can interrupt, so it wouldn't end by itself.

    The signal only wakes a thread that waits for it. The main thread goes on, as it may have
    been interrupted while it held a lock that closing needs, or that starting a thread needs."""
    came: queue.SimpleQueue[None] = queue.SimpleQueue()  # its put() may interrupt itself

    def end() -> None:
        came.get()
        closing = threading.Thread(target=close, daemon=True)
        closing.start()
        closing.join(10)
        os._exit(0)

    threading.Thread(target=end, name="exit-on-signal", daemon=True).start()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: came.put(None))


def _serve_worker(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Run a worker on the studio options' store until interrupted.

    On Ctrl-C or SIGTERM (systemd, Docker) its running jobs go back to the queue: another
    worker goes on with them.
    """
    from .application.context import AppContext

    ctx = _from_studio_options(parser, args, AppContext.from_settings)
    ctx.terminal_logs = True
    _stop_on_sigterm()
    ctx.groups.max_jobs = args.max_server_jobs
    only = _in_group(parser, ctx, args.group) if args.group else None

    def start(project: Any) -> Any:
        max_jobs = args.max_jobs or project.settings.max_jobs
        worker = project.worker(lease_seconds=args.lease_seconds, max_jobs=max_jobs)
        print(f"Worker {worker.name} on {project.store}", flush=True)
        return worker

    worker = start(only or ctx)
    if only is None:  # also those of groups that are made while it runs
        ctx.groups.start(lambda project: partial(_nothing, start(project)))
    try:
        while worker.is_alive():
            worker.join(1.0)
        ctx.close()
    except KeyboardInterrupt:
        ctx.close()
        # Everything is stored. Python would now wait for threads that run what can't be
        # cancelled, such as a function of a workflow
        sys.stdout.flush()
        os._exit(0)


def _nothing(*_: Any) -> None:
    """How to stop a worker that its project stops when it closes."""


def _from_studio_options(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    factory: Callable[..., Any],
    reads: bool = False,
    missing_store: bool = False,
) -> Any:
    """``factory`` (``create_app`` or ``AppContext.from_settings``) for the studio options.

    Without a project, one in the home folder is used, and created unless the command only
    ``reads``: then it works on an empty one that isn't kept. Such a command refuses a
    ``--store`` that doesn't exist, unless ``missing_store``: then it mustn't open it."""
    from .core.nosql_engine import is_database, store_file, store_problem

    if args.store is not None:
        if is_database(args.store) and not args.settings:
            parser.error("a store in a database needs --settings FILE, the project's settings file")
        problem = store_problem(args.store, creatable=True)
        if not problem and reads and not missing_store:
            problem = store_problem(args.store)
        if problem:
            parser.error(f"status store: {problem}")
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

    store = args.store
    assets = args.assets
    settings_path: Optional[Path]
    if args.settings:
        settings_path = args.settings
        if args.store is None and getattr(args, "command", None) == "studio":
            _create_served(parser, args.settings)
    elif args.store:
        settings_path = Path(store_file(args.store)).parent / SETTINGS_FILE
    elif Path(SETTINGS_FILE).is_file():
        settings_path = Path(SETTINGS_FILE)
    elif home_settings().is_file():
        settings_path = home_settings()
    elif reads:
        settings_path, store = None, "sqlite:///:memory:"
        assets = assets or ("files" if args.workflows or args.schemas or args.prompts else "store")
    else:
        settings_path = home_settings()
        _create_served(parser, settings_path, "workflow_status.sqlite")
        if getattr(args, "command", None) != "studio":
            print(f"Using the project in {settings_path.parent}", file=sys.stderr)
    try:
        return factory(
            store,
            args.workflows,
            args.schemas,
            args.prompts,
            None,
            args.model,
            args.mcp,
            args.model_registry,
            base_url=args.base_url,
            assets=assets,
            settings_path=settings_path,
            **({"reads": True} if reads else {}),
        )
    except SettingsError as e:
        parser.error(f"settings: {e}")


def _create_served(
    parser: argparse.ArgumentParser, path: Path, store: str = "studio.sqlite"
) -> bool:
    """Create the served project of the settings file ``path``, unless there is one."""
    from .application.project_settings import SettingsError, create_served_project
    from .core.nosql_engine import StoreFormatError

    try:
        said = create_served_project(path, store)
    except (OSError, StoreFormatError, SettingsError) as e:
        parser.error(f"can't create the project in {path.parent}: {e}")
    if said:
        print(said, file=sys.stderr)
    return said is not None


def _serve_mcp(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """``mcp``: the MCP server over stdio or streamable HTTP.

    Its client is an ``AsyncLocalClient`` on the studio options (it runs no schedules:
    a studio serving the same store does), or with ``--server`` an ``AsyncHttpClient``;
    it is closed on the server's event loop when the server stops.
    """
    import anyio

    from .interfaces.client import AsyncHttpClient, AsyncLocalClient
    from .interfaces.guard import MCP_TOKEN_VARIABLE, is_loopback
    from .mcp_server import READ_ONLY, TOOL_SETS, Offer, build_server

    sets = [name.strip() for name in (args.tools or "").split(",") if name.strip()]
    if unknown := [name for name in sets if name not in TOOL_SETS]:
        parser.error(f"--tools: {', '.join(unknown)} is none of {', '.join(TOOL_SETS)}")
    if args.tools is not None and not sets:
        parser.error(f"--tools: name at least one of {', '.join(TOOL_SETS)}")
    if args.read_only and args.workflow_tool:
        parser.error("--read-only leaves out workflows, which act: leave out --workflow-tool")
    offer = Offer([*sets, *([READ_ONLY] if args.read_only else [])], args.workflow_tool)
    client: Any
    if args.server:
        client = AsyncHttpClient(args.server, group=args.group)
    else:
        from .application.context import AppContext

        ctx = _from_studio_options(parser, args, AppContext.from_settings)
        ctx.run_worker = not args.no_worker
        ctx = _in_group(parser, ctx, args.group)
        client = AsyncLocalClient(ctx)

    token = os.environ.get(MCP_TOKEN_VARIABLE)
    if args.http and args.server and not token and not args.no_token:
        parser.error(
            f"whoever reaches {args.host}:{args.port} would act with your token at {args.server}: "
            f"set {MCP_TOKEN_VARIABLE} to a secret that clients send as a bearer token, or pass "
            "--no-token"
        )
    if args.http and args.no_token and not token and not is_loopback(args.host):
        print(f"Warning: anyone who can reach {args.host}:{args.port} can use it", file=sys.stderr)

    users = None if args.server else ctx

    async def serve() -> None:
        async with client:
            if not args.server and not args.no_worker:
                # Not only on its first run: a session that ended may have left runs behind
                await anyio.to_thread.run_sync(client.ctx.worker)
            server = build_server(client, args.server, lambda: offer)
            if args.http:
                await _serve_http(
                    server,
                    args.host,
                    args.port,
                    args.allowed_host,
                    token,
                    users,
                    args.no_token and not token,
                )
            else:
                await server.run_stdio_async()

    if not args.http and not args.server:  # uvicorn handles signals itself
        _exit_on_signals(ctx.close)
    anyio.run(serve)


async def _serve_http(
    server: Any,
    host: str,
    port: int,
    names: Sequence[str],
    token: Optional[str],
    users: Any = None,
    open_to_all: bool = False,
) -> None:
    """Serve the MCP ``server`` at ``/mcp``, with the checks of :mod:`.interfaces.guard`."""
    import uvicorn
    from mcp.server.transport_security import TransportSecuritySettings

    from .interfaces.guard import ALLOWED_ORIGINS, HostGuard, TokenGuard

    app = server.streamable_http_app(
        transport_security=TransportSecuritySettings(
            validate_host=False, allowed_origins=ALLOWED_ORIGINS
        )
    )
    guarded = HostGuard(TokenGuard(app, token, users, open_to_all), names)
    await uvicorn.Server(uvicorn.Config(guarded, host=host, port=port)).serve()


class _Store:
    """One store, without settings: the context of the store-only commands."""

    group = "default"  # as AppContext has one; whoever runs the command may use any

    def __init__(self, location: str, auto_create_dir: bool = False):
        self.root, self.store, self._auto_create_dir = Path.cwd(), location, auto_create_dir
        self._engine: Any = None

    def run_store(self) -> Any:
        from .application.errors import Invalid
        from .core.nosql_engine import StoreFormatError, open_store

        if self._engine is None:
            try:
                self._engine = open_store(self.store, auto_create_dir=self._auto_create_dir)
            except StoreFormatError as e:
                raise Invalid(str(e)) from e
        return self._engine

    def close(self) -> None:
        if self._engine is not None:
            self._engine.close()

    close_server = close


def _store_client(
    parser: argparse.ArgumentParser, args: argparse.Namespace, location: Optional[str], what: str
) -> Any:
    """``store``/``assets`` commands: an ``HttpClient`` for ``--server``, a ``LocalClient``
    on the store at ``location`` alone (no settings), else on the project of
    ``--store``/``--settings`` (as the other commands)."""
    from .interfaces.client import HttpClient, LocalClient

    if location is not None and (args.server or args.store or args.settings or args.group):
        parser.error(f"give either {what} or --server/--store/--settings/--group")
    if args.server:
        return HttpClient(args.server, group=args.group)
    if location is not None:
        store: Any = _Store(location, auto_create_dir=args.action == "import")
        return LocalClient(store)
    from .application.context import AppContext

    defaults = argparse.ArgumentParser(add_help=False)
    _add_studio_options(defaults)
    options = defaults.parse_args([])
    options.store, options.settings = args.store, args.settings
    importing = args.action == "import"
    reads = not importing or args.dry_run  # what is copied from isn't written to
    ctx = _from_studio_options(parser, options, AppContext.from_settings, reads, importing)
    return LocalClient(_in_group(parser, ctx, args.group))


def _copy_store(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """``store copy``: every collection of one store (or the ``--server``'s) into another,
    empty one."""
    from .application.errors import ApplicationError
    from .core.nosql_engine import resolve_store, same_store, store_problem
    from .interfaces.commands import fail

    if args.with_groups and (args.source or args.group):
        parser.error(
            "--with-groups copies the server of a project: leave out the source and --group"
        )
    client = _store_client(parser, args, args.source, "the source store")
    target = args.target
    try:
        if not args.server:
            if args.source is not None and (problem := store_problem(args.source)):
                parser.error(f"source: {problem}")
            if problem := store_problem(args.target, creatable=True):
                parser.error(f"target: {problem}")
            source = args.source or client.ctx.store
            if same_store(source, args.target):
                parser.error("source and target are the same store")
            target = resolve_store(Path.cwd(), args.target)  # the project's root may differ
        result = client.copy_store(target, args.dry_run, args.with_groups)
        copied = result.copied
    except ApplicationError as e:
        fail(e)
    finally:
        client.close()
    total = sum(copied.values())
    detail = ", ".join(f"{n} {c}" for c, n in sorted(copied.items()))
    verb = "Would copy" if args.dry_run else "Copied"
    print(f"{verb} {total} documents to {args.target}" + (f": {detail}" if detail else ""))
    if args.with_groups:
        if result.users is None:
            parser.exit(1, "Only the project: this Studio is too old to copy users and groups\n")
        people = result.users
        print(f"{verb} {people.get('users', 0)} users with {people.get('tokens', 0)} tokens")
        for name, counts in (result.groups or {}).items():
            print(f"{verb} {sum(counts.values())} documents of the group {name}")


def _show_key(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """``store key``: where the key comes from, or the key; or keep it in the keychain."""
    from .core import sqlcipher_engine as stores
    from .core.nosql_engine import StoreKeyError

    try:
        place = stores.key_place()
        if (args.to_keychain or args.from_keychain) and os.environ.get(stores.KEY_VARIABLE):
            parser.error(f"the key comes from {stores.KEY_VARIABLE}: unset it first")
        if args.from_keychain and place:
            if not _at_terminal():
                parser.error("--from-keychain asks for the key: run it in a terminal")
            _say("To show that you have a copy of the key, enter it.")
            stores.remove_from_keychain(_read_key())
        elif args.to_keychain and not place:
            stores.move_to_keychain(stores.store_key(_encrypted_store()))
        elif args.show:
            if not place:
                parser.error("the key isn't kept on this computer: whoever enters it has it")
            print(stores.store_key())
            return
        place = stores.key_place()
    except (StoreKeyError, OSError, ValueError) as e:
        parser.error(str(e))
    print(
        f"The key of your encrypted stores is in {place}"
        if place
        else "The key of your encrypted stores isn't kept on this computer: the Studio and "
        "commands in a terminal ask for it"
    )


def _encrypted_store() -> Optional[Path]:
    """The encrypted store of the project here or in the home folder, to check a key with."""
    from .application.project_settings import SETTINGS_FILE, home_settings, load_settings
    from .core.nosql_engine import SQLCIPHER_SCHEME, resolve_store, store_file

    for path in (Path(SETTINGS_FILE), home_settings()):
        store = resolve_store(path.parent, load_settings(path).store) or ""
        if store.startswith(SQLCIPHER_SCHEME) and Path(store_file(store)).is_file():
            return Path(store_file(store))
    return None


def _at_terminal() -> bool:
    return sys.stdin.isatty() and sys.stderr.isatty()


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def _read_key() -> str:
    from getpass import getpass

    try:
        return getpass("Key of your data (not shown): ").strip()
    except (EOFError, KeyboardInterrupt):
        _say("")
        sys.exit(130)


def _ask_in_terminal(question: Any) -> str:
    """Ask for the key of encrypted stores (``sqlcipher_engine.ask_with``)."""
    from .core.sqlcipher_engine import earlier_key_file, earlier_key_hint

    made = secrets.token_hex(32) if question.new else None
    if earlier := earlier_key_file():
        _say(f"{earlier_key_hint(earlier)}.")
    if made:
        _say(
            f"{question.path} will be encrypted. This is a new key for it:\n\n  {made}\n\n"
            "Put it into a password manager now. It isn't kept on this computer: you enter it at "
            "each start, and without it nobody can read the data. If you have a key from another "
            "project, you can use that one instead."
        )
    # Where nothing can tell whether a key is right, a mistyped one would do: ask twice
    before = made
    while True:
        key = _read_key()
        if problem := question.problem(key):
            _say(problem)
        elif key == before or not (question.new or question.path is None):
            return key
        else:
            _say("Enter it again." if made is None else "This isn't the new key. To use it, again:")
            before = key


def _back_up_store(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """``store backup``: a copy of a store in use, page by page."""
    from .core.nosql_engine import SQLiteEngine, StoreFormatError, open_store, store_problem

    args.server = None
    client = _store_client(parser, args, args.source, "the source store")
    try:
        location = args.source or client.ctx.store
        if problem := store_problem(location):
            parser.error(f"source: {problem}")
        with open_store(location, auto_create_dir=False) as store:
            if not isinstance(store, SQLiteEngine):
                parser.error("this store isn't SQLite: use tyrocraft store copy, or pg_dump")
            store.backup(args.target)
    except StoreFormatError as e:
        parser.error(f"source: {e}")
    except FileExistsError:
        parser.error(f"{args.target} exists: a backup is always a new file")
    except OSError as e:
        parser.error(f"target: {e}")
    finally:
        client.close()
    print(f"Backed up {location} to {args.target}")


def _assets(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """``assets import`` and ``assets export``, on a store, the project's or the
    ``--server``'s."""
    from .application.assets import KINDS
    from .application.errors import ApplicationError
    from .core.nosql_engine import store_problem
    from .interfaces.commands import fail

    importing = args.action == "import"
    client = _store_client(parser, args, args.location, "a store")
    try:
        if args.location is not None and (problem := store_problem(args.location, importing)):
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
        if not args.server and args.location is None:  # the project's root may differ
            directories = {k: d.resolve() for k, d in directories.items()}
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
    print(f"{verb} " + ", ".join(f"{n} {KINDS[k]}" for k, n in result.copied.items()))
    for path in result.replaced:
        print(f"Would replace {path}")


if __name__ == "__main__":
    main()
