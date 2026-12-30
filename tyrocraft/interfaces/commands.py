"""CLI commands derived from the :class:`~tyrocraft.interfaces.client.Client` protocol.

Each entry of :data:`COMMANDS` maps ``tyrocraft <group> <action>`` to one
client method. Its arguments come from the method's signature: parameters
without a default (and those in ``Command.positional``) become positional
arguments (``responder`` is always the ``--responder`` option), the others ``--options`` typed by their annotation
(``bool`` a flag, ``int``/``float`` a number, ``List[str]`` repeatable). The
help texts are in :mod:`tyrocraft.interfaces.command_help`. Document parameters (:data:`JSON_PARAMS`)
take a file path, ``-`` for stdin, or JSON text.

A command with ``call`` (``analytics``) runs that function on the client instead:
its arguments come from the function's signature, its result always prints as JSON
and its exit code is the one the function returns.

Results print as text, or with ``--json`` as the API's JSON body. Failures
print the error on stderr and exit with :data:`EXIT_CODES` of the error type.
"""

import argparse
import inspect
import json
import shlex
import sys
import time
import typing
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Mapping,
    NoReturn,
    Optional,
    Sequence,
    Tuple,
    Type,
)

from tyrocraft.application.errors import (
    ApplicationError,
    BadRequest,
    Conflict,
    Forbidden,
    Invalid,
    NotFound,
    Unauthorized,
    Unavailable,
)
from tyrocraft.application.models import Run, RunAccepted, WorkflowExport, dump
from tyrocraft.application.runs import start_definition
from tyrocraft.interfaces.client import Client, LocalClient
from tyrocraft.interfaces.command_help import COMMAND_HELP, GROUP_HELP, PARAM_HELP

#: Exit code per error type (the first match in the error's MRO); 1 otherwise.
EXIT_CODES: Dict[Type[ApplicationError], int] = {
    BadRequest: 2,
    NotFound: 3,
    Conflict: 4,
    Unavailable: 4,
    Forbidden: 5,
    Unauthorized: 5,
    Invalid: 6,
}

#: Exit codes of a started run that waits for a person, and after Ctrl-C
EXIT_SUSPENDED, EXIT_INTERRUPTED = 7, 130
#: How long Ctrl-C waits for the run to stop
CANCEL_WAIT_SECONDS = 5.0

#: Parameters that hold a JSON document (a file path, ``-`` for stdin, or JSON text).
JSON_PARAMS = frozenset({"document", "workflow_input", "task", "response", "nodes", "xml", "calls"})
#: Option names that differ from the parameter name.
RENAMED = {"workflow_input": "input"}
#: Run statuses that mean the run is still going (``--wait`` polls past them).
ACTIVE = ("queued", "running")


#: How the names of the methods that only read start
READS = (
    *("list_", "get_", "validate_", "export_", "check_", "read_", "resume_plan", "asset_history"),
    *("run_events", "events", "logs", "improvement_evidence", "browse", "extra_checks"),
    *("learning_report",),
    *("login_activity", "access_changes", "token_changes", "token_runs", "export_settings"),
)


@dataclass(frozen=True)
class Command:
    """``tyrocraft <group> [<action>]``: one client method, or ``call``."""

    group: str
    action: Optional[str]
    method: str
    fixed: Mapping[str, Any] = field(default_factory=dict)
    exclude: Tuple[str, ...] = ()
    text: Tuple[str, ...] = ()  # document parameters passed as text, verbatim
    positional: Tuple[str, ...] = ()  # optional parameters taken as positional arguments
    # instead of the method: call(client, **arguments) -> (result printed as JSON, exit code)
    # (of one that starts a run: -> RunAccepted)
    call: Optional[Callable[..., Any]] = None

    @property
    def name(self) -> str:
        return f"{self.group} {self.action}" if self.action else self.group

    @property
    def reads(self) -> bool:
        """Whether it only reads, so that it creates no project of its own."""
        return self.call is analytics or self.method.startswith(READS)

    @property
    def function(self) -> Callable[..., Any]:
        """``call``, else the client method: its signature, hints and docstring."""
        return self.call or getattr(Client, self.method)

    @property
    def params(self) -> List[inspect.Parameter]:
        signature = inspect.signature(self.function)
        skip = {"self", "client", *self.fixed, *self.exclude}
        return [p for p in signature.parameters.values() if p.name not in skip]


def analytics(
    client: Client, workflow_id: Optional[str] = None, node: Optional[str] = None, last: str = "200"
) -> Tuple[Dict[str, Any], int]:
    """Workflow analytics as JSON: every workflow, one workflow (KPIs, history,
    recommendations) or one node (segments, top errors); exit code 1 when a workflow
    degrades or has recommendations.

    ``last``: runs for the history, node analysis and recommendations, a number or
    ``all`` (KPIs and trends use the last 50).
    """
    if last != "all" and not (last.isdigit() and int(last) >= 1):
        raise BadRequest("--last must be a whole number from 1, or all")
    if node and not workflow_id:
        raise BadRequest("--node needs a workflow_id")
    runs = None if last == "all" else int(last)

    def worse(trends: List[Dict[str, Any]]) -> bool:
        return any(t["direction"] == "worse" for t in trends)

    if not workflow_id:
        result = dump(client.analytics_overview())
        alarm = any(
            r["degrading_nodes"] or r["recommendations"] or worse(r["trend"])
            for r in result["workflows"]
        )
        return result, int(alarm)
    kpis = dump(client.workflow_analytics(workflow_id))
    found = dump(client.workflow_recommendations(workflow_id, runs))["recommendations"]
    if node:
        result = dump(client.node_analysis(workflow_id, node, runs))
        trend = kpis["nodes"].get(node, {"trend": []})["trend"]
        result["recommendations"] = [r for r in found if r["node_id"] == node]
        result["trend"] = trend
        return result, int(bool(result["recommendations"]) or worse(trend))
    result = {
        "workflow_id": workflow_id,
        "kpis": kpis,
        "history": dump(client.workflow_history(workflow_id, runs)),
        "recommendations": found,
    }
    trends = kpis["workflow"]["trend"] + [t for n in kpis["nodes"].values() for t in n["trend"]]
    return result, int(bool(found) or worse(trends))


def run_file(
    client: Client,
    file: str,
    workflow_input: Optional[Dict[str, Any]] = None,
    dry_run: bool = False,
) -> RunAccepted:
    """Start a run of the workflow file at a path, recorded in the project as every run."""
    if not isinstance(client, LocalClient):
        raise BadRequest(
            "run executes a file of this machine: leave out --server, or save the workflow there "
            "(workflows save) and use runs start"
        )
    path = Path(file)
    if not path.is_file():
        raise NotFound(f"no such file: {file}")
    try:
        definition = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Invalid(f"{file} is not a JSON file: {e}") from e
    if not isinstance(definition, dict):
        raise Invalid(f"{file} is not a workflow definition: it has to be a JSON object")
    return RunAccepted(
        run_id=start_definition(client.ctx, definition, workflow_input or {}, dry_run)
    )


_NO_ANSWER = ("action", "response", "idempotency_key")
_VERB_ONLY = (*_NO_ANSWER, "holder")
COMMANDS: Tuple[Command, ...] = (
    Command("run", None, "run_file", call=run_file),
    Command("workflows", "list", "list_workflows"),
    Command("workflows", "get", "get_workflow"),
    Command("workflows", "validate", "validate_workflow"),
    Command("workflows", "save", "save_workflow", text=("document",)),
    Command("workflows", "history", "asset_history"),
    Command("workflows", "export", "export_workflow"),
    Command("schemas", "list", "list_schemas"),
    Command("schemas", "get", "get_schema"),
    Command("runs", "list", "list_runs"),
    Command("runs", "get", "get_run"),
    Command("runs", "node", "get_node_run"),
    Command("runs", "start", "start_run", exclude=("started_by",)),
    Command("runs", "resume", "resume_run"),
    Command("runs", "resume-plan", "resume_plan"),
    Command("runs", "cancel", "cancel_run"),
    Command("runs", "events", "run_events"),
    Command("events", None, "events"),
    Command("logs", None, "logs"),
    Command("build", None, "start_build", exclude=("started_by",)),
    Command("bpmn", "read", "read_bpmn", text=("xml",)),
    Command("bpmn", "build", "build_bpmn", text=("xml",)),
    Command("escalations", "list", "list_escalations"),
    Command("escalations", "get", "get_escalation"),
    Command("escalations", "claim", "act_on_escalation", {"verb": "claim"}, _VERB_ONLY),
    Command("escalations", "release", "act_on_escalation", {"verb": "release"}, _VERB_ONLY),
    Command("escalations", "resolve", "act_on_escalation", {"verb": "resolve"}, ("holder",)),
    Command("escalations", "take-over", "act_on_escalation", {"verb": "take-over"}, _NO_ANSWER),
    Command("schedules", "list", "list_schedules"),
    Command("schedules", "get", "get_schedule"),
    Command("schedules", "create", "create_schedule"),
    Command("schedules", "update", "update_schedule"),
    Command("schedules", "delete", "delete_schedule"),
    Command("schedules", "check", "check_schedule"),
    Command("settings", "get", "get_settings"),
    Command("settings", "set", "save_settings"),
    Command("settings", "export", "export_settings"),
    Command("settings", "import", "import_settings"),
    Command("recommendations", "list", "list_recommendations"),
    Command("recommendations", "propose", "propose_recommendation"),
    Command("recommendations", "acknowledge", "acknowledge"),
    Command("recommendations", "mark-applied", "mark_applied"),
    Command("recommendations", "dismiss", "dismiss"),
    Command("recommendations", "apply", "apply_prompt"),
    Command("learning", "report", "learning_report"),
    Command("decisions", None, "list_decisions"),
    Command("show-again", None, "show_again"),
    Command("improvement", "targets", "list_improvement_targets"),
    Command("improvement", "evidence", "improvement_evidence"),
    Command("improvement", "review", "record_improvement_review"),
    Command("lessons", "list", "list_lessons"),
    Command("lessons", "propose", "propose_lesson"),
    Command("lessons", "approve", "review_lesson", {"verb": "approve"}),
    Command("lessons", "reject", "review_lesson", {"verb": "reject"}, ("text",)),
    Command("lessons", "propose-change", "propose_lesson_change"),
    Command("lessons", "accept", "review_lesson_change", {"verb": "accept"}),
    Command("lessons", "decline", "review_lesson_change", {"verb": "decline"}, ("text",)),
    Command("lessons", "change", "change_lesson", {}, ("pinned",)),
    Command("lessons", "pin", "change_lesson", {"pinned": True}, ("text",)),
    Command("lessons", "unpin", "change_lesson", {"pinned": False}, ("text",)),
    Command("lessons", "delete", "delete_lesson"),
    Command("lessons", "delete-old", "delete_old_lessons"),
    Command("users", "list", "list_users"),
    Command("users", "members", "list_members"),
    Command("users", "add", "add_user"),
    Command("users", "set-role", "set_role"),
    Command("users", "disable", "disable_user"),
    Command("users", "enable", "enable_user"),
    Command("users", "remove", "remove_user"),
    Command("users", "link", "login_link"),
    Command("users", "changes", "access_changes"),
    Command("groups", "list", "list_groups"),
    Command("groups", "create", "create_group"),
    Command("groups", "rename", "rename_group"),
    Command("groups", "delete", "delete_group"),
    Command("workflows", "copy", "copy_workflow", positional=("name",)),
    Command("logins", "list", "login_activity"),
    Command("logins", "seen", "activity_seen"),
    Command("logins", "end", "end_login"),
    Command("tokens", "list", "list_tokens"),
    Command("tokens", "create", "create_token"),
    Command("tokens", "revoke", "revoke_token"),
    Command("tokens", "runs", "token_runs"),
    Command("tokens", "changes", "token_changes"),
    Command("models", None, "list_models"),
    Command("tools", None, "list_tools"),
    Command("mcp-servers", None, "list_mcp_servers"),
    Command("builder-workflows", None, "list_builder_workflows"),
    Command("extra-checks", None, "extra_checks"),
    Command("browse", None, "browse", positional=("path",)),
    Command("analytics", None, "analytics", positional=("workflow_id",), call=analytics),
)
#: Commands that start a run: ``--wait`` prints the finished run.
STARTS = ("run_file", "start_run", "start_build", "build_bpmn", "resume_run")


def add_commands(
    commands: "argparse._SubParsersAction[Any]",
    common: argparse.ArgumentParser,
) -> None:
    """Add every command of :data:`COMMANDS` to ``commands``; ``common`` is their parent
    parser (the client options: ``--server``, ``--store``, ``--settings``, ...)."""
    groups: Dict[str, Any] = {}
    for command in COMMANDS:
        summary = COMMAND_HELP[command.name]
        if command.action is None:
            parser = commands.add_parser(
                command.group, help=summary, description=summary, parents=[common]
            )
        else:
            if command.group not in groups:
                group = commands.add_parser(
                    command.group,
                    help=GROUP_HELP[command.group],
                    description=GROUP_HELP[command.group],
                )
                groups[command.group] = group.add_subparsers(dest="action", required=True)
            parser = groups[command.group].add_parser(
                command.action, help=summary, description=summary, parents=[common]
            )
        _add_arguments(parser, command)
        if command.method in STARTS:
            parser.add_argument(
                "--wait",
                action="store_true",
                help="Wait for the run to finish and print it (always so without --server: "
                "the run lives in this process)",
            )
        if command.method in (*STARTS, "get_run"):
            parser.add_argument(
                "--output-only",
                action="store_true",
                help="Print just the run's output as JSON, for scripts (waits for the run)",
            )
        if command.method == "run_events":
            parser.add_argument(
                "--follow",
                action="store_true",
                help="Print the events as they come (one per line) until the run has finished",
            )
        parser.set_defaults(client_command=command)


def _add_arguments(parser: argparse.ArgumentParser, command: Command) -> None:
    hints = typing.get_type_hints(command.function)
    for param in command.params:
        name = RENAMED.get(param.name, param.name)
        hint = hints.get(param.name, Any)
        kind = _kind(hint)
        if param.name in JSON_PARAMS:
            meta = "JSON" if param.name not in command.text else "FILE"
            kwargs: Dict[str, Any] = {"metavar": meta}
        elif kind is bool and param.default is None:  # unsaid is something else than no
            kwargs = {"action": argparse.BooleanOptionalAction}
        elif kind is bool:
            kwargs = {"action": "store_true"}
        elif kind is list:
            kwargs = {"action": "append", "metavar": name.upper()}
        else:
            kwargs = {"type": kind} if kind in (int, float) else {}
        help_text = PARAM_HELP.get(f"{command.name}.{param.name}") or PARAM_HELP[param.name]
        kwargs["help"] = help_text.replace("%", "%%")
        required = param.default is inspect.Parameter.empty
        if param.name in command.positional:
            parser.add_argument(param.name, nargs="?", default=param.default, **kwargs)
        elif required and param.name != "responder":
            parser.add_argument(param.name, **kwargs)
        else:
            option = "--" + name.replace("_", "-")
            if not required and (kind is not bool or param.default is None):
                kwargs["default"] = param.default
            if (
                param.name == "responder"
            ):  # who is logged in, else it is needed: the use case says so
                required, kwargs["default"] = False, ""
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
    Exit code 0, :data:`EXIT_CODES` for an error, 1 for a waited run that failed,
    :data:`EXIT_SUSPENDED` for one that waits for a person, 130 after Ctrl-C.
    """
    command: Command = args.client_command
    started: Optional[str] = None
    try:
        kwargs = {
            p.name: (
                _document(getattr(args, p.name), p.name in command.text)
                if p.name in JSON_PARAMS
                else getattr(args, p.name)
            )
            for p in command.params
        }
        if command.call is not None and command.method not in STARTS:
            result, code = command.call(client, **kwargs)
            print(json.dumps(result, indent=2, default=str))
            sys.exit(code)
        if getattr(args, "follow", False):
            _follow(client, kwargs["run_id"], kwargs["after"], args.json)
            return
        method = partial(command.call, client) if command.call else getattr(client, command.method)
        result = method(**command.fixed, **kwargs)
        for warning in getattr(result, "warnings", []) if command.method in STARTS else []:
            print(f"warning: {warning}", file=sys.stderr)
        if command.method in STARTS and (local or args.wait or args.output_only):
            started = result.run_id
            result = _wait(client, started)
    except KeyboardInterrupt:
        _interrupted(client, started, local)
    except ApplicationError as e:
        fail(e)
    if getattr(args, "output_only", False):
        _print_output(dump(result))
    if isinstance(result, WorkflowExport) and not args.json:
        sys.stdout.write(result.content)  # the file itself, e.g. to redirect into one
        return
    data = dump(result)
    text = RENDER.get(command.method, render)
    print(json.dumps(data, indent=2, default=str) if args.json else text(data))
    if command.method == "save_settings" and data.get("api_key_withheld"):
        print(
            f"{data['settings']['base_url']} doesn't get the API key yet: "
            "save again with --send-key, or restart the Studio",
            file=sys.stderr,
        )
    if code := _problem(command, data):
        sys.exit(code)
    if command.method in STARTS and data.get("status") == "failed":
        sys.exit(1)
    if command.method in STARTS and data.get("status") == "suspended":
        print(_how_to_go_on(data, args, local), file=sys.stderr)
        sys.exit(EXIT_SUSPENDED)


def _problem(command: Command, data: Dict[str, Any]) -> int:
    """The exit code of a result that reports a problem in a field, 0 for none."""
    if command.method == "validate_workflow" and not data["valid"]:
        return EXIT_CODES[Invalid]
    if command.method == "get_schema" and data.get("error"):
        return EXIT_CODES[Invalid]
    if command.method in ("list_tools", "list_mcp_servers") and data.get("error"):
        return EXIT_CODES[Unavailable]
    return 0


def _output(run: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The payload with the run's output, None if it has none (yet); a build's is the workflow."""
    build = run.get("build") or {}
    if build.get("workflow_definition"):
        return {"data": build["workflow_definition"]}
    for payload in run.get("payloads") or []:
        if payload["kind"] == "output" and payload.get("node_id") is None:
            return dict(payload)
    return None


def _print_output(run: Dict[str, Any]) -> NoReturn:
    """``--output-only``: just the run's output on stdout, or on stderr why there is none."""
    output = _output(run)
    if run.get("status") == "succeeded" and output and not output.get("truncated"):
        print(json.dumps(output["data"], indent=2, default=str))
        sys.exit(0)
    if run.get("status") == "succeeded":
        error = "its output is too large to be stored whole" if output else "it stored no output"
    else:
        error = run.get("error") or "it has no output yet"
    print(f"run {run['run_id']} is {run.get('status') or 'started'}: {error}", file=sys.stderr)
    sys.exit(EXIT_SUSPENDED if run.get("status") == "suspended" else 1)


def _render_run(run: Dict[str, Any]) -> str:
    """A run as text: how it went, a line per node, then its output."""
    if "nodes" not in run:  # started on a server, not waited for
        return render(run)
    facts = {
        "run_id": run["run_id"],
        "workflow": f"{run.get('workflow_id')} {run.get('version') or ''}".rstrip(),
        "status": run.get("status"),
        "error": run.get("error"),
        "started by": run.get("started_by"),
        "duration": _seconds(run.get("duration_ms")),
        "tags": ", ".join(run.get("tags") or []),
    }
    lines = [f"{key}: {value}" for key, value in facts.items() if value]
    if run["nodes"]:
        lines.append("nodes:")
    for node in run["nodes"]:
        parts = (node["node_id"], node.get("status"), _seconds(node.get("duration_ms")))
        error = f"  {node['error']}" if node.get("error") else ""
        lines.append("  " + "  ".join(p for p in parts if p) + error)
    if output := _output(run):
        if output.get("truncated"):
            lines += ["output (too large to be stored whole):", str(output.get("preview"))]
        else:
            lines += ["output:", json.dumps(output["data"], indent=2, default=str)]
    return "\n".join(lines)


def _seconds(duration_ms: Any) -> str:
    return "" if duration_ms is None else f"{duration_ms / 1000:.1f} s"


def _render_validation(result: Dict[str, Any]) -> str:
    lines = result["errors"] if not result["valid"] else ["valid"]
    warnings = [f"warning: {w}" for w in (result.get("run") or {}).get("warnings") or []]
    skipped = result.get("checks_skipped")
    more = [f"not checked yet: {', '.join(skipped)}"] if skipped else []
    return "\n".join([*lines, *more, *warnings])


#: How the text form of a method's result differs from :func:`render`
def _render_users(result: Dict[str, Any]) -> str:
    """The users as a table, with their roles as text."""
    rows = [
        {
            "name": user["name"],
            "roles": "super_admin"
            if user["super_admin"]
            else ", ".join(f"{role} in {group}" for group, role in user["groups"].items()),
            "disabled": user["disabled"],
            "created_at": user["created_at"],
        }
        for user in result["users"]
    ]
    return render({"users": rows})


def _render_new_user(result: Dict[str, Any]) -> str:
    return f"{_render_users({'users': [result['user']]})}\n{_render_new_token(result['token'])}"


def _render_new_token(token: Dict[str, Any]) -> str:
    until = token["expires_at"] or "never"
    shown = f"token: {token['token']}\nIt is only shown now. It expires: {until}"
    if made_with := token.get("made_with"):
        shown += f"\nIt ends with the token it was made with ({made_with}), at the latest"
    if only_from := token.get("only_from"):
        shown += f"\nIt only works from {', '.join(only_from)}"
    return shown


def _render_tokens(result: Dict[str, Any]) -> str:
    limits = {k: v for k, v in result.items() if k != "tokens" and v is not None}
    return render({"tokens": result["tokens"], **limits})


def _render_revoked(revoked: Dict[str, Any]) -> str:
    if revoked["runs_active"] is None:
        revoked = {**revoked, "problem": "The server doesn't say which runs go on: it is older"}
    return render(revoked)


def _render_link(link: Dict[str, Any]) -> str:
    shown = (
        f"Add this to the Studio's address, e.g. http://127.0.0.1:8765/{link['path']}\n"
        f"It logs {link['user']} in, once, until {link['expires_at']}"
    )
    if made_with := link.get("made_with"):
        shown += f"\nThe login ends with the token the link was made with ({made_with})"
    return shown


def _render_export(exported: Dict[str, Any]) -> str:
    return json.dumps(exported, indent=2)


RENDER: Dict[str, Callable[[Dict[str, Any]], str]] = {
    "validate_workflow": _render_validation,
    "learning_report": lambda report: str(report["markdown"]).rstrip(),
    "list_users": _render_users,
    "add_user": _render_new_user,
    "create_token": _render_new_token,
    "list_tokens": _render_tokens,
    "revoke_token": _render_revoked,
    "login_link": _render_link,
    "export_settings": _render_export,  # to redirect into a file
    **dict.fromkeys((*STARTS, "get_run"), _render_run),
}


def _interrupted(client: Client, run_id: Optional[str], local: bool) -> NoReturn:
    """After Ctrl-C: cancel the run this process executes; one of a server goes on."""
    message = "interrupted"
    if run_id is not None and not local:
        message = f"interrupted: run {run_id} goes on at the server (cancel it with runs cancel)"
    elif run_id is not None:
        try:
            client.cancel_run(run_id, "Ctrl-C")
            deadline = time.monotonic() + CANCEL_WAIT_SECONDS
            while (
                client.get_run(run_id).status in (*ACTIVE, "suspended")
                and time.monotonic() < deadline
            ):
                time.sleep(0.05)
            message = f"interrupted: run {run_id} is {client.get_run(run_id).status}"
        except (ApplicationError, KeyboardInterrupt) as e:  # it had ended, or Ctrl-C again
            message = f"interrupted: {e}" if str(e) else message
    print(message, file=sys.stderr)
    sys.exit(EXIT_INTERRUPTED)


#: The options that say which project a command works on, and with what
PROJECT_OPTIONS = (
    "server",
    "settings",
    "store",
    "workflows",
    "schemas",
    "prompts",
    "assets",
    "base_url",
    "model",
    "mcp",
    "model_registry",
)


def _how_to_go_on(run: Dict[str, Any], args: argparse.Namespace, local: bool) -> str:
    """What a suspended run waits for, and the commands that answer it and go on."""
    options = "".join(
        f" --{name.replace('_', '-')} {shlex.quote(str(value))}"
        for name in PROJECT_OPTIONS
        if (given := getattr(args, name, None)) is not None
        for value in (given if isinstance(given, list) else [given])
    )
    lines = [f"Run {run['run_id']} waits for a person."]
    for escalation in run.get("escalations") or []:
        if escalation.get("status") not in ("open", "claimed"):
            continue
        actions = [str(action["id"]) for action in escalation.get("actions") or []]
        lines += [
            f"{escalation.get('title') or escalation.get('node_id')} ({' or '.join(actions)}):",
            f"  tyrocraft escalations resolve {escalation['escalation_id']} "
            f"--responder YOU --action {actions[0] if actions else 'ACTION'}{options}",
        ]
    if local:
        lines += ["Then go on:", f"  tyrocraft runs resume {run['run_id']}{options}"]
    return "\n".join(lines)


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


def _wait(client: Client, run_id: str, poll: float = 0.2) -> Run:
    while (run := client.get_run(run_id)).status in ACTIVE:
        time.sleep(poll)
    return run


def _follow(client: Client, run_id: str, after: int, as_json: bool, poll: float = 0.5) -> None:
    """Print the run's events after ``after`` as they come, until it has finished."""
    while True:
        page = client.run_events(run_id, after)
        for event in map(dump, page.events):
            print(json.dumps(event, default=str) if as_json else _event_line(event), flush=True)
        after = page.next_after
        if page.finished:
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
