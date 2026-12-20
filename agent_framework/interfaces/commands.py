"""CLI commands derived from the :class:`~agent_framework.interfaces.client.Client` protocol.

Each entry of :data:`COMMANDS` maps ``agent-framework <group> <action>`` to one
client method. Its arguments come from the method's signature: parameters
without a default (and those in ``Command.positional``) become positional
arguments (``responder`` is always the ``--responder`` option), the others ``--options`` typed by their annotation
(``bool`` a flag, ``int``/``float`` a number, ``List[str]`` repeatable). The
help text is the method's docstring. Document parameters (:data:`JSON_PARAMS`)
take a file path, ``-`` for stdin, or JSON text.

Results print as text, or with ``--json`` as the API's JSON body. Failures
print the error on stderr and exit with :data:`EXIT_CODES` of the error type.
"""

import argparse
import inspect
import json
import sys
import time
import typing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, NoReturn, Optional, Sequence, Tuple, Type

from agent_framework.application.errors import (
    ApplicationError,
    BadRequest,
    Conflict,
    Forbidden,
    Invalid,
    NotFound,
    Unavailable,
)
from agent_framework.interfaces.client import Client

#: Exit code per error type (the first match in the error's MRO); 1 otherwise.
EXIT_CODES: Dict[Type[ApplicationError], int] = {
    BadRequest: 2,
    NotFound: 3,
    Conflict: 4,
    Unavailable: 4,
    Forbidden: 5,
    Invalid: 6,
}

#: Parameters that hold a JSON document (a file path, ``-`` for stdin, or JSON text).
JSON_PARAMS = frozenset({"document", "workflow_input", "task", "response"})
#: Option names that differ from the parameter name.
RENAMED = {"workflow_input": "input"}
#: Run statuses that mean the run is still going (``--wait`` polls past them).
ACTIVE = ("queued", "running")


@dataclass(frozen=True)
class Command:
    """``agent-framework <group> [<action>]``: one client method."""

    group: str
    action: Optional[str]
    method: str
    fixed: Mapping[str, Any] = field(default_factory=dict)
    exclude: Tuple[str, ...] = ()
    text: Tuple[str, ...] = ()  # document parameters passed as text, verbatim
    positional: Tuple[str, ...] = ()  # optional parameters taken as positional arguments

    @property
    def params(self) -> List[inspect.Parameter]:
        signature = inspect.signature(getattr(Client, self.method))
        skip = {"self", *self.fixed, *self.exclude}
        return [p for p in signature.parameters.values() if p.name not in skip]


_VERB_ONLY = ("action", "response", "idempotency_key")
COMMANDS: Tuple[Command, ...] = (
    Command("workflows", "list", "list_workflows"),
    Command("workflows", "get", "get_workflow"),
    Command("workflows", "validate", "validate_workflow"),
    Command("workflows", "save", "save_workflow", text=("document",)),
    Command("workflows", "history", "asset_history"),
    Command("schemas", "list", "list_schemas"),
    Command("schemas", "get", "get_schema"),
    Command("runs", "list", "list_runs"),
    Command("runs", "get", "get_run"),
    Command("runs", "node", "get_node_run"),
    Command("runs", "start", "start_run"),
    Command("runs", "cancel", "cancel_run"),
    Command("runs", "events", "run_events"),
    Command("events", None, "events"),
    Command("build", None, "start_build"),
    Command("escalations", "list", "list_escalations"),
    Command("escalations", "get", "get_escalation"),
    Command("escalations", "claim", "act_on_escalation", {"verb": "claim"}, _VERB_ONLY),
    Command("escalations", "release", "act_on_escalation", {"verb": "release"}, _VERB_ONLY),
    Command("escalations", "resolve", "act_on_escalation", {"verb": "resolve"}),
    Command("schedules", "list", "list_schedules"),
    Command("schedules", "get", "get_schedule"),
    Command("schedules", "create", "create_schedule"),
    Command("schedules", "update", "update_schedule"),
    Command("schedules", "delete", "delete_schedule"),
    Command("schedules", "check", "check_schedule"),
    Command("settings", "get", "get_settings"),
    Command("settings", "set", "save_settings"),
    Command("recommendations", "list", "list_recommendations"),
    Command("recommendations", "acknowledge", "acknowledge"),
    Command("recommendations", "dismiss", "dismiss"),
    Command("browse", None, "browse", positional=("path",)),
)
#: Commands that start a run: ``--wait`` prints the finished run.
STARTS = ("start_run", "start_build")


def add_commands(
    commands: "argparse._SubParsersAction[argparse.ArgumentParser]",
    common: argparse.ArgumentParser,
) -> None:
    """Add every command of :data:`COMMANDS` to ``commands``; ``common`` is their parent
    parser (the client options: ``--server``, ``--store``, ``--settings``, ...)."""
    groups: Dict[str, Any] = {}
    for command in COMMANDS:
        doc = inspect.getdoc(getattr(Client, command.method)) or ""
        summary = " ".join(doc.split("\n\n")[0].split()).replace("``", "")
        if command.action is None:
            parser = commands.add_parser(command.group, help=summary, parents=[common])
        else:
            if command.group not in groups:
                group = commands.add_parser(command.group, help=f"{command.group.capitalize()}")
                groups[command.group] = group.add_subparsers(dest="action", required=True)
            parser = groups[command.group].add_parser(
                command.action, help=summary, parents=[common]
            )
        _add_arguments(parser, command)
        if command.method in STARTS:
            parser.add_argument(
                "--wait",
                action="store_true",
                help="Wait for the run to finish and print it (always so without --server: "
                "the run lives in this process)",
            )
        if command.method == "run_events":
            parser.add_argument(
                "--follow",
                action="store_true",
                help="Print the events as they come (one per line) until the run has finished",
            )
        parser.set_defaults(client_command=command)


def _add_arguments(parser: argparse.ArgumentParser, command: Command) -> None:
    hints = typing.get_type_hints(getattr(Client, command.method))
    for param in command.params:
        name = RENAMED.get(param.name, param.name)
        hint = hints.get(param.name, Any)
        kind = _kind(hint)
        if param.name in JSON_PARAMS:
            meta = "JSON" if param.name not in command.text else "FILE"
            helptext = "a file, - for stdin" + (", or JSON text" if meta == "JSON" else "")
            kwargs: Dict[str, Any] = {"metavar": meta, "help": helptext}
        elif kind is bool:
            kwargs = {"action": "store_true"}
        elif kind is list:
            kwargs = {"action": "append", "metavar": name.upper()}
        else:
            kwargs = {"type": kind} if kind in (int, float) else {}
        required = param.default is inspect.Parameter.empty
        if param.name in command.positional:
            parser.add_argument(param.name, nargs="?", default=param.default, **kwargs)
        elif required and param.name != "responder":
            parser.add_argument(param.name, **kwargs)
        else:
            option = "--" + name.replace("_", "-")
            if not required and kind is not bool:
                kwargs["default"] = param.default
            parser.add_argument(option, dest=param.name, required=required, **kwargs)


def _kind(hint: Any) -> Any:
    """``bool``, ``int``, ``float``, ``list`` or ``str`` for an annotation."""
    args = [a for a in typing.get_args(hint) if a is not type(None)]
    if typing.get_origin(hint) is typing.Union and len(args) == 1:
        hint = args[0]
    if typing.get_origin(hint) in (list, List):
        return list
    return hint if hint in (bool, int, float) else str


def _document(value: Any, text: bool) -> Any:
    """A document argument: ``-`` (stdin), a file, or JSON text; text kept verbatim."""
    if value is None:
        return None
    if value == "-":
        content = sys.stdin.read()
    elif Path(value).is_file():
        content = Path(value).read_text(encoding="utf-8")
    elif text:
        raise BadRequest(f"no file at {value}")
    else:
        content = value
    if text:
        return content
    try:
        return json.loads(content)
    except json.JSONDecodeError as e:
        raise BadRequest(f"neither a file nor JSON: {value} ({e})") from e


def run(client: Client, args: argparse.Namespace, local: bool) -> None:
    """Run ``args.client_command`` on ``client``; print the result and exit.

    ``local``: the client runs in this process, so a started run is waited for.
    Exit code 0, :data:`EXIT_CODES` for an error, 1 for a waited run that failed.
    """
    command: Command = args.client_command
    try:
        kwargs = {
            p.name: (
                _document(getattr(args, p.name), p.name in command.text)
                if p.name in JSON_PARAMS
                else getattr(args, p.name)
            )
            for p in command.params
        }
        if getattr(args, "follow", False):
            _follow(client, kwargs["run_id"], kwargs["after"], args.json)
            return
        result = getattr(client, command.method)(**command.fixed, **kwargs)
        if command.method in STARTS and (local or args.wait):
            result = _wait(client, result["run_id"])
    except ApplicationError as e:
        fail(e)
    print(json.dumps(result, indent=2, default=str) if args.json else render(result))
    if command.method in STARTS and result.get("status") == "failed":
        sys.exit(1)


def fail(error: ApplicationError) -> NoReturn:
    """Print ``error`` on stderr and exit with its :func:`exit_code`."""
    print(f"error: {_message(error)}", file=sys.stderr)
    sys.exit(exit_code(error))


def exit_code(error: ApplicationError) -> int:
    """The exit code of ``error``'s type (:data:`EXIT_CODES`, else 1)."""
    return next((EXIT_CODES[t] for t in type(error).__mro__ if t in EXIT_CODES), 1)


def _message(error: ApplicationError) -> str:
    problems = error.errors
    if isinstance(problems, dict):
        problems = [f"{k}: {v}" for k, v in problems.items()]
    return error.message + ("".join(f"\n  {p}" for p in problems) if problems else "")


def _wait(client: Client, run_id: str, poll: float = 0.2) -> Dict[str, Any]:
    while (run := client.get_run(run_id))["status"] in ACTIVE:
        time.sleep(poll)
    return run


def _follow(client: Client, run_id: str, after: int, as_json: bool, poll: float = 0.5) -> None:
    """Print the run's events after ``after`` as they come, until it has finished."""
    while True:
        page = client.run_events(run_id, after)
        for event in page["events"]:
            print(json.dumps(event, default=str) if as_json else _event_line(event), flush=True)
        after = page["next_after"]
        if page["finished"]:
            return
        time.sleep(poll)


def _event_line(event: Dict[str, Any]) -> str:
    """An event as one line: seq, time, kind, what changed and its status."""
    subject = event.get("node_id") or event.get("escalation_id") or event.get("build_run_id")
    parts = (event["seq"], event["at"], event["kind"], subject, event.get("event"), event["status"])
    return "  ".join(str(p) for p in parts if p is not None)


def render(result: Any) -> str:
    """A result as text: ``key: value`` lines, lists of records as tables."""
    if not isinstance(result, dict):
        return json.dumps(result, indent=2, default=str)
    lines: List[str] = []
    for key, value in result.items():
        if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
            lines.append(f"{key}:")
            lines.extend("  " + row for row in _table(value))
        elif isinstance(value, (dict, list)):
            lines.append(f"{key}: {json.dumps(value, default=str)}")
        else:
            lines.append(f"{key}: {value}")
    return "\n".join(lines)


def _table(rows: Sequence[Dict[str, Any]], width: int = 40) -> List[str]:
    """The scalar columns of ``rows`` (those of the first row), aligned."""
    scalar = (str, int, float, bool, type(None))
    columns = [k for k, v in rows[0].items() if isinstance(v, scalar)]

    def cell(value: Any) -> str:
        text = "" if value is None else str(value)
        return text if len(text) <= width else text[: width - 1] + "…"

    cells = [[cell(r.get(c)) for c in columns] for r in rows]
    widths = [max(len(c), *(len(row[i]) for row in cells)) for i, c in enumerate(columns)]
    lines = [[c.upper() for c in columns], *cells]
    return [
        "  ".join(v.ljust(w) for v, w in zip(line, widths, strict=True)).rstrip() for line in lines
    ]
