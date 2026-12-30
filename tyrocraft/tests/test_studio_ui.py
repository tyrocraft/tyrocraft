"""The Studio's UI: its pages and shared helpers (static/), beyond the API tests in test_studio."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Iterator, List, Tuple

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from tyrocraft.application.project_settings import OWN_MCP_SERVER  # noqa: E402
from tyrocraft.core.agent_memory import NodeMemory  # noqa: E402
from tyrocraft.core.dependency_graph import execution_plan  # noqa: E402
from tyrocraft.core.lessons_effect import NO_ANSWER
from tyrocraft.core.nosql_engine import open_store  # noqa: E402
from tyrocraft.core.schema_validator import SchemaValidator  # noqa: E402
from tyrocraft.core.status_logger import WorkflowStatusLogger  # noqa: E402
from tyrocraft.studio import create_app  # noqa: E402
from tyrocraft.tests.helpers import needs_browser  # noqa: E402
from tyrocraft.tests.studio_helpers import (  # noqa: E402
    _finished,
    _inbox_app,
    _open_escalation,
    _start,
    _start_approval,
    _wait_for,
)
from tyrocraft.tests.test_analytics import Recorder, _task  # noqa: E402

STATIC_DIR = Path(__file__).resolve().parents[1] / "studio" / "static"
EXAMPLES_DIR = Path(__file__).resolve().parents[1] / "workflows" / "templates"


# ------------------------------------------------------------ helpers (lib.js), run in Node

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js to run lib.js")

_LIB_SCRIPT = """
const lib = require(process.argv[1]);
const calls = JSON.parse(require("fs").readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(calls.map(([name, args]) => lib[name](...args))));
"""


def _lib(*calls: Tuple[str, List[Any]]) -> List[Any]:
    """Each (function, arguments) of lib.js called in Node, its results."""
    done = subprocess.run(
        ["node", "-e", _LIB_SCRIPT, str(STATIC_DIR / "lib.js")],
        input=json.dumps(calls),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)  # type: ignore[no-any-return]


@needs_node
def test_unread_runs_are_top_level_runs_that_finished_since_they_were_read() -> None:
    def run(run_id: str, status: str, minute: int, **fields: Any) -> Dict[str, Any]:
        at = f"2026-01-01T12:{minute:02}:00.123456+00:00"
        return {"run_id": run_id, "status": status, "finished_at": at, **fields}

    runs = [
        run("read", "failed", 1),
        run("failed", "failed", 2),
        run("abandoned", "abandoned", 5),
        run("succeeded", "succeeded", 4),
        run("cancelled", "cancelled", 4),
        run("dry", "failed", 4, tags=["dry-run"]),
        run("child", "failed", 4, parent_run_id="failed"),
        {"run_id": "going", "status": "running"},
    ]
    since = runs[0]["finished_at"]
    failed, both, none = _lib(
        ("unreadRuns", [runs, {"failed": since, "succeeded": None}]),
        ("unreadRuns", [runs, {"failed": since, "succeeded": since}]),
        ("unreadRuns", [runs, {"failed": None, "succeeded": None}]),
    )
    assert [r["run_id"] for r in failed] == ["abandoned", "failed"]
    assert [r["run_id"] for r in both] == ["abandoned", "succeeded", "failed"]
    assert none == []


@needs_node
def test_message_parts_finds_json_and_python_data() -> None:
    options = {
        "url": "/chat",
        "files": None,
        "stream": False,
        "timeout": 1799.94,
        "messages": [{"role": "user", "content": "It's \"new\"\n\\ caf\xe9 \x07 {'a': ["}],
        "empty": {},
    }
    cases: List[Tuple[str, Any]] = [
        (f"Request options: {options!r}", [{"text": "Request options: "}, {"value": options}]),
        (json.dumps(options), [{"value": options}]),
        (
            "Response: 200 Headers({'etag': 'W/\"4\"'}) done",
            [{"text": "Response: 200 Headers("}, {"value": {"etag": 'W/"4"'}}, {"text": ") done"}],
        ),
        (
            "value=(b'HTTP/1.1', 200, [(b'a', b'b')])",
            [{"text": "value="}, {"value": ["HTTP/1.1", 200, [["a", "b"]]]}],
        ),
        (
            "{'cast': <class 'a.B'>, 'at': f(1, 'x)'), 'id': 12345678901234567890, 3: 1}",
            [
                {
                    "value": {
                        "cast": "<class 'a.B'>",
                        "at": "f(1, 'x)')",
                        "id": "12345678901234567890",
                        "3": 1,
                    }
                }
            ],
        ),
    ]
    # Text without any, or with data that is cut off, stays as it is
    for text in [
        "",
        "Node a (run b) started [1/2] {x}",
        "('one')",
        "['a' is b]",
        "{'a': [{'b': 1}, {'c",
    ]:
        cases.append((text, [{"text": text}]))
    assert _lib(*[("messageParts", [text]) for text, _ in cases]) == [parts for _, parts in cases]


NOW = 1_800_000_000_000  # ms
HOUR = 3600 * 1000


def _iso(ms_before_now: float) -> str:
    return datetime.fromtimestamp((NOW - ms_before_now) / 1000, tz=UTC).isoformat()


@needs_node
def test_elapsed_counts_whole_seconds() -> None:
    cases = [-5_000, 0, 42_900, 60_000, 125_000]  # a server clock ahead counts from 0
    assert _lib(*[("elapsed", [_iso(before), NOW]) for before in cases]) == [
        "0 s",
        "0 s",
        "42 s",
        "1 min 0 s",
        "2 min 5 s",
    ]


@needs_node
def test_timeout_of_a_definition() -> None:
    cases: List[Any] = [
        None,
        {},
        {"value": 0},
        {"value": 90},
        {"value": 5, "unit": "minutes"},
        {"timeout_seconds": 120, "value": 5, "unit": "minutes"},
    ]
    assert _lib(*[("timeoutOf", [spec]) for spec in cases]) == [
        None,
        None,
        None,
        {"value": 90, "unit": "seconds"},
        {"value": 5, "unit": "minutes"},
        {"value": 120, "unit": "seconds"},
    ]


@needs_node
def test_ago_says_how_long_ago_in_words() -> None:
    cases = [0, 59_000, 5 * 60_000, 3 * HOUR, 30 * HOUR, 4 * 24 * HOUR]
    assert _lib(*[("ago", [_iso(before), NOW]) for before in cases]) == [
        "just now",
        "just now",
        "5 min ago",
        "3 h ago",
        "yesterday",
        "4 d ago",
    ]
    assert _lib(("ago", [None, NOW])) == [""]


def _run(status: str, before_ms: float = HOUR, tags: Any = (), ms: Any = 1000) -> Dict[str, Any]:
    return {"status": status, "started_at": _iso(before_ms), "tags": list(tags), "duration_ms": ms}


RUNS = [
    _run("running"),
    _run("queued"),
    _run("suspended"),
    _run("failed", ms=4000),
    _run("abandoned"),
    _run("succeeded", ms=1000),
    _run("succeeded", ms=2000),
    _run("succeeded", tags=["dry-run"], ms=10),
    _run("cancelled"),
    _run("succeeded", before_ms=48 * HOUR, ms=99_000),  # older than a day
]


#: The server's counts for RUNS, and three rejected ones
BY_STATUS = {
    "all": 13,
    "queued": 1,
    "running": 1,
    "suspended": 1,
    "succeeded": 4,
    "failed": 1,
    "rejected": 3,
    "cancelled": 1,
    "abandoned": 1,
}


@needs_node
def test_status_chips_group_and_count_runs() -> None:
    counts, failed, dry_hidden = _lib(
        ("statusCounts", [BY_STATUS]),
        ("filterRuns", [RUNS, "failed"]),
        ("filterRuns", [RUNS, "succeeded", True]),
    )
    assert counts == {
        "all": 13,
        "running": 2,
        "waiting": 1,
        "failed": 2,
        "rejected": 3,
        "succeeded": 4,
        "cancelled": 1,
    }
    assert [run["status"] for run in failed] == ["failed", "abandoned"]
    assert len(dry_hidden) == 3


@needs_node
def test_a_rejection_is_shown_as_one() -> None:
    failed = {"status": "failed", "nodes": []}
    by_ann = {"resolution": {"outcome": "fail", "responder": "Ann"}}
    assert _lib(
        ("shownStatus", [failed]),
        ("shownStatus", [{**failed, "rejected": True}]),
        ("shownStatus", [{"status": "failed", "error_cause": "RejectedError"}]),  # a node
        ("shownStatus", [{"status": "succeeded", "rejected": False}]),
    ) == ["failed", "rejected", "rejected", "succeeded"]
    [head, failures] = _lib(
        ("headline", [{**failed, "rejected": True, "escalations": [by_ann]}]),
        ("filterRuns", [[failed, {**failed, "rejected": True}], "failed"]),
    )
    assert (head["tone"], head["title"]) == ("rejected", "Rejected by Ann")
    error = "Node 'ask' failed: 'reject' was taken without asking a person, which fails the node"
    [head] = _lib(("headline", [{**failed, "rejected": True, "error": error}]))
    assert (head["tone"], head["title"]) == ("rejected", "Rejected without asking")
    assert failures == [failed]


@needs_node
def test_a_request_says_what_it_is_about_and_when_it_decides_itself() -> None:
    at = "2026-01-01T12:00:00Z"
    now = 1767265200000  # 11:00
    asks = {
        "context": {"reply": "Dear  Ann,\nthanks", "sent": False, "order": {"id": 7}},
        "timeout_at": at,
        "on_timeout": "reject",
        "actions": [{"id": "reject", "label": "Reject"}],
    }
    assert _lib(
        ("word", ["suspended"]),
        ("word", ["failed"]),
        ("requestKind", ["tool_approval"]),
        ("requestLine", [asks]),
        ("requestLine", [{"context": {"a": "x" * 200}}, 10]),
        ("requestDeadline", [asks, now + 1000]),
        ("requestDeadline", [asks, now - 7200_000]),
        ("requestDeadline", [asks, now - 2 * 86400_000]),
        ("requestDeadline", [{}, now]),
    ) == [
        "waiting",
        "failed",
        "tool call to approve",
        "Dear Ann, thanks · 7",
        "x" * 9 + "…",
        {"text": "times out in 59 min: Reject", "urgent": True},
        {"text": "times out in 3 h: Reject", "urgent": False},
        None,
        None,
    ]


@needs_node
def test_usual_times_are_chosen_and_others_stay_cron() -> None:
    usual = ["5 * * * *", "30 7 * * *", "0 9 * * 1-5", "15 18 * * 0", "0 8 * * 5"]
    other = [
        "*/5 * * * *",
        "0 9 1 * *",
        "0 9,12 * * *",
        "0 9 * * 1,3",
        "0 25 * * *",
        "",
        "0 * * * 1",
    ]
    choices = _lib(*(("scheduleChoice", [cron]) for cron in [*usual, *other]))
    assert [c["every"] for c in choices[:5]] == ["hour", "day", "weekdays", "week", "week"]
    assert (choices[3]["time"], choices[3]["day"]) == ("18:15", "0")
    assert {c["every"] for c in choices[5:]} == {"custom"}
    assert _lib(*(("cronOf", [c]) for c in choices[:5])) == usual


@needs_node
def test_only_steps_that_close_no_loop_are_offered() -> None:
    waits = {"a": [], "b": ["a"], "c": ["b"], "d": []}
    nodes = [{"node_id": i, "dependencies": d} for i, d in waits.items()]
    loop = [{"node_id": "x", "dependencies": ["y"]}, {"node_id": "y", "dependencies": ["x"]}]
    assert _lib(
        ("possibleDependencies", [nodes, "a"]),
        ("possibleDependencies", [nodes, "c"]),
        ("possibleDependencies", [nodes, "d"]),
        ("possibleDependencies", [loop, "x"]),
    ) == [["d"], ["a", "d"], ["a", "b", "c"], []]


@needs_node
def test_trigger_names_how_a_run_started() -> None:
    runs = [
        {"tags": []},
        {"tags": ["scheduled"]},
        {"tags": ["mcp"]},
        {"tags": ["dry-run"]},
        {"tags": ["dry-run", "draft"]},
        {},
    ]
    assert _lib(*[("trigger", [run]) for run in runs]) == [
        "manual",
        "scheduled",
        "MCP client",
        "dry run",
        "dry run · draft",
        "manual",
    ]


# ------------------------------------------------------------ app bar


def test_app_bar_has_the_sections_a_more_menu_and_the_inbox() -> None:
    index = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    nav = re.search(r"<nav[^>]*>(.*?)</nav>", index, re.S)
    assert nav is not None
    sections = re.findall(r'data-section="([a-z]+)"', nav.group(1))
    assert sections == [
        "runs",
        "workflows",
        "schedules",
        "analytics",
        "learning",
        "logs",
        "schemas",
        "inbox",
    ]
    [more] = re.findall(r'<details class="more">(.*?)</details>', nav.group(1), re.S)
    assert re.findall(r'data-section="([a-z]+)"', more) == ["learning", "logs", "schemas"]
    side = index.split('<div class="bar-side">')[1].split("</header>")[0]
    assert re.findall(r'(?:id|data-section)="([a-z]+)"', side) == [
        "live",
        "help",
        "theme",
        "settings",
        "me",
    ]
    assert '<script src="lib.js" defer>' in index


def test_new_workflow_links_open_the_start_page() -> None:
    # Only resuming the draft links to the editor; every other link asks how to start
    app = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    links = re.findall(r'(?:href: |linkButton\()"#/create"[^\n]*', app)
    assert len(links) == 1 and "Resume draft" in links[0]


def test_create_start_points_to_the_prebuilt_builder() -> None:
    # The start chooser links "Describe it" to the builder by its prebuilt file name
    app = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    assert '"prebuilt:clarify_and_build.json"' in app
    assert (STATIC_DIR.parents[1] / "workflows" / "clarify_and_build.json").is_file()


def test_templates_are_yours_and_the_packages_without_the_builders_simplest_first() -> None:
    def workflow(file: str, nodes: Any) -> Dict[str, Any]:
        return {"file": file, "node_count": nodes, "prebuilt": file.startswith("prebuilt:")}

    shipped = [
        workflow(f"prebuilt:templates/{p.name}", len(json.loads(p.read_text())["nodes"]))
        for p in sorted(EXAMPLES_DIR.glob("*.json"))
    ]
    listed = [
        workflow("broken.json", None),
        workflow("mine.json", 4),
        workflow("prebuilt:clarify_and_build.json", 2),
        *shipped,
    ]
    (found,) = _lib(("templates", [listed]))
    assert [(w["file"].removeprefix("prebuilt:templates/"), w.get("level")) for w in found] == [
        ("single_task_summary.json", "Starter"),
        ("reply_approval.json", "Starter"),
        ("simple_sequential_workflow.json", "Intermediate"),
        ("mine.json", None),
        ("expense_approval.json", "Intermediate"),
        ("parallel_analysis_workflow.json", "Intermediate"),
        ("support_ticket_triage.json", "Advanced"),
        ("broken.json", None),
    ]


# ------------------------------------------------------------ run page helpers


def _node(
    node_id: str, start: float, end: Any, status: str = "succeeded", **extra: Any
) -> Dict[str, Any]:
    """A node execution from start to end ms after NOW - 10 s (end None: still running)."""
    base = NOW - 10_000
    return {
        "node_run_id": f"{node_id}-{start}",
        "node_id": node_id,
        "status": status,
        "started_at": _iso(NOW - (base + start)),
        "finished_at": None if end is None else _iso(NOW - (base + end)),
        **extra,
    }


@needs_node
def test_node_tree_lists_children_under_their_container() -> None:
    nodes = [
        _node("loop", 0, 300),
        _node("step", 10, 100, parent_node_id="loop"),
        _node("step", 110, 200, parent_node_id="loop"),
        _node("after", 300, 400),
    ]
    (tree,) = _lib(("nodeTree", [nodes]))
    assert [(node["node_id"], level) for node, level in tree] == [
        ("loop", 0),
        ("step", 1),
        ("step", 1),
        ("after", 0),
    ]


@needs_node
def test_timeline_places_executions_on_the_run_axis() -> None:
    run = {
        "started_at": _iso(10_000),
        "finished_at": _iso(9_000),
        "nodes": [_node("a", 0, 250), _node("b", 250, 1000), _node("c", 500, None, "running")],
    }
    (placed,) = _lib(("timeline", [run, NOW - 9_000]))
    assert placed["span_ms"] == 1000
    rows = {row["node_id"]: row for row in placed["rows"]}
    assert (rows["a"]["offset"], rows["a"]["width"]) == (0, 0.25)
    assert (rows["b"]["offset"], rows["b"]["width"]) == (0.25, 0.75)
    assert rows["c"]["running"] and rows["c"]["offset"] == 0.5 and rows["c"]["width"] == 0.5


@needs_node
def test_executions_lost_with_their_worker_give_way_to_later_ones() -> None:
    lost = {"node_id": "review", "status": "failed", "error_cause": "WorkerStopped"}
    again = {"node_id": "review", "status": "succeeded"}
    broken = {"node_id": "send", "status": "failed", "error_cause": "ValueError"}
    current, only_lost, headline = _lib(
        ("currentExecutions", [[lost, again, broken]]),
        ("currentExecutions", [[lost]]),
        ("headline", [{"status": "failed", "nodes": [lost, again, broken]}]),
    )
    assert current == [again, broken]
    assert only_lost == [lost]
    assert headline["node_id"] == "send"


@needs_node
def test_answer_forms_start_from_the_context_fields_of_the_same_name_and_type() -> None:
    schema = {
        "type": "object",
        "properties": {
            "reply": {"type": "string"},
            "note": {"type": ["string", "null"]},
            "score": {"type": "integer"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "tone": {"enum": ["warm", "cool"], "type": "string"},
            "missing": {"type": "string"},
            "untyped": {},
        },
    }
    context = {"reply": "Hi", "note": "n", "score": 3, "tags": ["a"], "tone": "warm", "other": 1}
    assert _lib(
        ("prefill", [schema, context]),
        ("prefill", [schema, {"reply": 1, "note": None, "score": 1.5, "tags": {}, "tone": "loud"}]),
        ("prefill", [schema, {"untyped": 1}]),
        ("prefill", [schema, "Hi"]),
        ("prefill", [{"type": "string"}, context]),
    ) == [
        {"reply": "Hi", "note": "n", "score": 3, "tags": ["a"], "tone": "warm"},
        None,
        None,
        None,
        None,
    ]


@needs_node
def test_a_form_fields_text_is_copied_and_pasted_by_its_type() -> None:
    texts = {"type": "array", "items": {"type": "string"}}
    listed = {"type": "array", "items": {"type": "integer"}}
    objects = {"type": "array", "items": {"type": "object"}}
    cases: List[Tuple[Dict[str, Any], Any, str]] = [
        ({"type": "string"}, "two\nlines ", "two\nlines "),
        ({"type": ["null", "integer"]}, 3, "3"),
        ({"type": "boolean"}, False, "false"),
        (texts, ["a", "b"], "a\nb"),
        (texts, ["a\nb", "c"], json.dumps(["a\nb", "c"], indent=2)),
        (listed, [1, 2], "1\n2"),
        (objects, [{"a": 1}], json.dumps([{"a": 1}], indent=2)),
        ({"properties": {}}, {"a": None}, json.dumps({"a": None}, indent=2)),
    ]
    assert _lib(*[("fieldText", [value]) for _, value, _ in cases]) == [t for *_, t in cases]
    assert _lib(*[("fieldValue", [s, text]) for s, _, text in cases]) == [v for _, v, _ in cases]
    short = {"type": "string", "maxLength": 50}
    keyed = [{"id": "x"}]
    assert _lib(
        ("fieldText", [None]),
        ("fieldValue", [short, " one\n line \n"]),
        ("fieldValue", [{"enum": [1, "b"]}, "1", [1, "b"]]),
        ("fieldValue", [objects, json.dumps(keyed), ["x"], "id"]),
    ) == ["", "one line", 1, keyed]


@needs_node
@pytest.mark.parametrize(
    ("arguments", "problem"),
    [
        ([{"type": "string"}, "  "], "no text"),
        ([{"type": "integer"}, "1.5"], "Not a whole number"),
        ([{"type": "number"}, "x"], "Not a number"),
        ([{"type": "boolean"}, "yes"], "Not true or false"),
        ([{"type": "string"}, "c", ["a", "b"]], "Not one of the choices: c"),
        ([{"type": "object"}, "[1]"], "Not a JSON object"),
        ([{"type": "object"}, "{"], "Not JSON"),
        ([{"type": "array", "items": {"type": "object"}}, "{}"], "Not a JSON list"),
        ([{"type": "array", "items": {"type": "integer"}}, "1\nx"], "Not a number"),
        ([{"type": "array", "items": {"type": "string"}, "maxItems": 1}, "a\nb"], "More than 1"),
        ([{"type": "array", "items": {"type": "object"}}, '[{"id": "y"}]', ["x"], "id"], "choices"),
    ],
)
def test_pasted_text_that_does_not_fit_a_form_field_is_refused(
    arguments: List[Any], problem: str
) -> None:
    with pytest.raises(AssertionError, match=problem):
        _lib(("fieldValue", arguments))


@needs_node
def test_nodes_to_look_at_come_first() -> None:
    def node(node_id: str, failed: Any, first_pass: Any = None) -> Dict[str, Any]:
        older = {"failure_rate": 0.9, "first_pass_rate": 0.1}
        newest = {"failure_rate": failed, "first_pass_rate": first_pass}
        return {"node_id": node_id, "points": [older, newest]}

    unmeasured = {"node_id": "unmeasured", "points": [{"failure_rate": None}]}
    nodes = [
        node("fine", 0, 1),
        unmeasured,
        node("retries", 0, 0.5),
        node("fails", 0.4, 0.6),
        node("worse", 0.1, 0.9),
        node("better", 0, 1),
    ]
    kpis = {
        "worse": {"trend": [{"metric": "failure_rate", "direction": "worse"}]},
        "better": {"trend": [{"metric": "failure_rate", "direction": "better"}]},
    }
    ranked, unranked, gap = _lib(
        ("worstFirst", [nodes, kpis]),
        ("worstFirst", [nodes, None]),
        ("latestValue", [[{"a": 0}, {"a": None}, {}], "a"]),
    )
    assert [n["node_id"] for n in ranked] == [
        "worse",
        "fails",
        "retries",
        "fine",
        "unmeasured",
        "better",
    ]
    assert [n["node_id"] for n in unranked][:3] == ["fails", "worse", "retries"]
    assert gap == 0


@needs_node
def test_errors_lead_with_their_cause() -> None:
    overloaded = (
        "Node 'find' (task) execution failed: LLM call failed: Error code: 503 - "
        "{'error': {'message': \"Model isn't ready\", 'type': 'server_error'}}"
    )
    group = f"Node 'gather' failed: Group execution failed: find: {overloaded}; hints: more"
    node = {"node_id": "find", "status": "failed", "error": overloaded}
    quoted = "Node 'a' failed: Input {'message': 'Hi'} is not valid"
    results = _lib(
        ("errorCause", [overloaded]),
        ("errorCause", [group]),
        ("errorCause", [quoted]),
        ("errorCause", ["Cancelled by kim"]),
        ("errorCause", ["Error code: 401"]),
        ("errorCause", ["x" * 300 + "\nmore"]),
        ("runErrorCause", [{"status": "failed", "error": group, "nodes": [node]}]),
        # The failed node was handled; the run ended for another reason
        ("runErrorCause", [{"status": "failed", "error": "Timed out after 5 s", "nodes": [node]}]),
    )
    assert results == [
        "Model isn't ready (503)",
        "Model isn't ready (503)",
        "Input {'message': 'Hi'} is not valid",
        "Cancelled by kim",
        "Error code: 401",
        "x" * 239 + "…",
        "Model isn't ready (503)",
        "Timed out after 5 s",
    ]


@needs_node
def test_headline_names_the_node_a_run_failed_at() -> None:
    failed = {
        "status": "failed",
        "nodes": [
            _node("group", 0, 100, "failed"),
            _node("inner", 10, 90, "failed", parent_node_id="group"),
            _node("other", 0, 50),
        ],
    }
    results = _lib(
        ("headline", [failed]),
        ("headline", [{"status": "failed", "nodes": []}]),
        ("headline", [{"status": "suspended", "nodes": []}]),
        ("headline", [{"status": "succeeded", "nodes": []}]),
    )
    assert results == [
        {"tone": "failed", "lead": "Failed", "title": "Failed at inner", "node_id": "inner"},
        {"tone": "failed", "lead": "Failed", "title": "Failed", "node_id": None},
        {"tone": "suspended", "title": "Waiting for a person", "node_id": None},
        {"tone": "succeeded", "title": "Succeeded", "node_id": None},
    ]


@needs_node
def test_tokens_add_up_the_node_executions() -> None:
    run = {"nodes": [{"total_tokens": 10}, {"total_tokens": 5}, {}]}
    assert _lib(("tokens", [run]), ("tokens", [{"nodes": [{}]}])) == [15, None]


# ------------------------------------------------------------ workflow page helpers


@needs_node
def test_workflow_stats_summarise_the_recent_real_runs() -> None:
    runs = [
        _run("succeeded", tags=["dry-run"]),  # newest, but a dry run
        _run("running"),
        _run("failed", ms=3000),
        _run("succeeded", ms=1000),
        _run("succeeded", ms=2000),
        _run("cancelled"),
    ]
    stats, empty = _lib(("workflowStats", [runs]), ("workflowStats", [[]]))
    assert stats["last"]["status"] == "running"
    assert (stats["finished"], stats["success_rate"], stats["p95_ms"]) == (3, 2 / 3, 3000)
    assert empty == {"last": None, "finished": 0, "success_rate": None, "p95_ms": None}


def test_stats_by_workflow_group_runs_by_workflow_id() -> None:
    runs = [
        {**_run("failed"), "workflow_id": "a"},
        {**_run("succeeded"), "workflow_id": "b"},
        {**_run("succeeded"), "workflow_id": "a"},
    ]
    (stats,) = _lib(("statsByWorkflow", [runs]))
    assert sorted(stats) == ["a", "b"]
    assert stats["a"]["last"]["status"] == "failed" and stats["a"]["success_rate"] == 0.5
    assert stats["b"]["finished"] == 1


WORKFLOWS = [
    {
        "file": "triage.json",
        "workflow_id": "triage",
        "workflow_name": "Ticket Triage",
        "prebuilt": False,
    },
    {
        "file": "notes.json",
        "workflow_id": "notes",
        "description": "Summarise meeting notes",
        "prebuilt": False,
    },
    {
        "file": "prebuilt:clarify_task.json",
        "workflow_id": "build",
        "workflow_name": "Clarify a task",
        "prebuilt": True,
    },
    {
        "file": "prebuilt:templates/reply_approval.json",
        "workflow_id": "reply_approval",
        "workflow_name": "Reply Approval",
        "prebuilt": True,
    },
]


def test_filter_workflows_by_kind_and_words() -> None:
    def files(*args: Any) -> List[str]:
        (found,) = _lib(("filterWorkflows", [WORKFLOWS, *args]))
        return [w["file"] for w in found]

    assert len(files()) == 4
    assert files("", "yours") == ["triage.json", "notes.json"]
    assert files("", "prebuilt") == ["prebuilt:clarify_task.json"]
    assert files("", "example") == ["prebuilt:templates/reply_approval.json"]
    assert files("TRIAGE") == ["triage.json"]  # case ignored
    assert files("meeting summarise") == ["notes.json"]  # every word, in any field
    assert files("build", "yours") == []


def test_cron_text_puts_common_expressions_in_words() -> None:
    cases = {
        "0 9 * * 1-5": "At 09:00 on weekdays",
        "30 8,17 * * *": "At 08:30, 17:30 every day",
        "*/15 * * * *": "Every 15 minutes",
        "* * * * *": "Every minute",
        "5 * * * *": "Every hour at :05",
        "0 */6 * * *": "Every 6 hours at :00",
        "0 7 * * 0,6": "At 07:00 on weekends",
        "0 7 * * 1,3": "At 07:00 on Mon, Wed",
        "0 7 * * 2-4": "At 07:00 on Tue–Thu",
        "0 0 1 * *": "At 00:00 on day 1 of the month",
        "0 0 1 1,7 *": "At 00:00 on day 1 of the month in Jan, Jul",
        "0 9 * * MON": None,  # names: left to the cron itself
        "0 9 * *": None,
        "61 9 * * *": None,
        "": None,
    }
    got = _lib(*[("cronText", [expression]) for expression in cases])
    assert dict(zip(cases, got, strict=True)) == cases


def test_analytics_overview_cells_are_labelled_for_phone_cards() -> None:
    analytics = (STATIC_DIR / "analytics.js").read_text(encoding="utf-8")
    overview = analytics.split("function renderAnalyticsOverview", 1)[1].split("\nfunction ", 1)[0]
    for label in (
        "Runs",
        "Success",
        "Duration",
        "Tokens",
        "Degrading",
        "Recommendations",
    ):
        assert f'"data-label": "{label}"' in overview
    assert 'class: "workflow-cell"' in overview


@needs_node
def test_log_helpers() -> None:
    traceback = (
        "Traceback (most recent call last):\n  File \"a.py\", line 1\nKeyError: 'x'\n\n"
        "During handling of the above exception, another exception occurred:\n\n"
        'Traceback (most recent call last):\n  File "b.py", line 2\n    call()\n'
        "ValueError: two problems\n  first\nFor details see the docs\n"
    )
    today, yesterday, error, plain, *origins = _lib(
        ("logTime", ["2026-12-22T10:05:09.042123+00:00", 1_798_020_000_000 - 72_000_000]),
        ("logTime", ["2026-12-20T10:05:09+00:00", 1_798_020_000_000]),
        ("errorLine", [traceback]),
        ("errorLine", ["just text"]),
        ("logOrigin", ["tyrocraft.runtime.worker"]),
        ("logOrigin", ["tyrocraft.runtime.scheduler"]),
        ("logOrigin", ["tyrocraft.core.schedules"]),  # a record of an older version
        ("logOrigin", ["tyrocraft.application.settings"]),
        ("logOrigin", ["uvicorn.error"]),
        ("logOrigin", ["httpx"]),
    )
    assert re.fullmatch(r"\d\d:\d5:09\.042", today)
    assert re.fullmatch(r"\d+ Dec \d\d:\d5:09\.000", yesterday)
    assert (error, plain) == ("ValueError: two problems", "just text")
    assert origins == ["Worker", "Scheduler", "Scheduler", "Studio", "Server", "httpx"]


def _function(source: str, name: str) -> str:
    return source.split(f"function {name}(", 1)[1].split("\nfunction ", 1)[0]


def test_run_panel_choices_are_segmented_and_kept_per_workflow() -> None:
    app = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    panel = _function(app, "inputEditor") + _function(app, "runPanel")
    # The choice is stored under the workflow's key, not under the choice itself
    assert "runModes.set(key, value)" in panel and "inputViews.set(key, value)" in panel
    assert panel.count('class: "segmented') == 2
    assert '"chip on"' not in panel


def test_one_form_component_shows_and_edits_json() -> None:
    app = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    assert app.count('"schema-object"') == 1
    assert "schemaForm(" in _function(app, "inputEditor")  # the Run panel and schedules
    assert "schemaForm(" in _function(app, "valueView")
    for shown in ("payloadPanel", "questionCard", "renderEscalation"):
        assert "valueView(" in _function(app, shown), shown
    assert "schemaForm(" in _function(app, "answerControls")


def test_page_frame_is_shared() -> None:
    app = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    index = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
    # The connection state always shows, so the top bar never shifts
    assert 'idle: "Idle"' in _function(app, "setLive")
    assert 'class="live idle"' in index
    # An error page links back to its section, not always to the runs
    assert "← All runs" not in app
    assert 'header a[data-section="${section}"]' in app
    # The values typed into the run form are not bold like their labels
    assert ".run-input-form :is(input, select, textarea) { font-weight: var(--regular); }" in css


def test_dry_run_header_says_dry_run_once() -> None:
    app = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    run_page = app.split("// A dry run says so once", 1)[1].split("show(", 1)[0]
    assert 'model !== "dry-run"' in run_page
    assert "lib.trigger(run)" in run_page.split("dry ?", 1)[1]


def test_side_column_is_shared_by_actions_tiles_and_panel() -> None:
    app = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
    # The run and workflow pages mark their actions and the run's tiles for the side column
    assert app.count('class: "page-actions side-actions"') == 2
    assert 'class: "tiles side-tiles"' in app
    # One width for all of them, so their edges line up
    assert "--side-w: calc((100% - 3 * var(--gap)) / 4);" in css
    for rule in (
        ".panel-slot { flex: 0 0 var(--side-w); max-width: var(--side-w);",
        ".workflow-layout > .run-panel { flex: 0 0 var(--side-w); max-width: var(--side-w); }",
        ".page-actions.side-actions { flex: 0 0 var(--side-w);",
        "--columns: repeat(4, minmax(0, 1fr));",
        ".tiles.side-tiles { grid-template-columns: var(--columns); }",
        ":is(.tiles, .chart-grid).side-columns { grid-template-columns: var(--columns); }",
    ):
        assert rule in css, rule


def test_detail_pages_use_the_shared_breadcrumb() -> None:
    sources = {
        name: (STATIC_DIR / name).read_text(encoding="utf-8")
        for name in ("app.js", "analytics.js", "schedules.js")
    }
    every = "\n".join(sources.values())
    # No page keeps the old "← Section" back link; each uses crumbs()
    assert not re.search(r'"← (All |Inbox|Analytics)', every)
    for crumb in (
        'crumbs(["#/", "Runs"]',
        'section = ["#/workflows", "Workflows"]',  # workflowHead's crumb
        'crumbs(["#/schemas", "Schemas"]',
        'crumbs(["#/inbox", "Inbox"]',
        'const crumb = ["#/analytics", "Analytics"]',
    ):
        assert crumb in every, crumb


def test_schedules_list_workflows_like_the_other_lists() -> None:
    schedules = (STATIC_DIR / "schedules.js").read_text(encoding="utf-8")
    assert 'class: "workflow-cell"' in schedules and 'class: "run-name"' in schedules
    assert 'class: "row-action" }, group(' in schedules
    for label in ("Next run", "Last run"):
        assert f'"data-label": "{label}"' in schedules


def test_workflow_analytics_tab_has_the_workflow_page_head() -> None:
    app = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    analytics = (STATIC_DIR / "analytics.js").read_text(encoding="utf-8")
    # One head for every tab of the workflow page
    assert "workflowHead(detail, downloadMessage)" in _function(app, "renderWorkflow")
    tab = _function(analytics, "renderWorkflowAnalytics")
    assert "workflowHead(detail, downloadMessage, crumb)" in tab


def test_a_recommendation_for_the_whole_workflow_links_to_no_node() -> None:
    analytics = (STATIC_DIR / "analytics.js").read_text(encoding="utf-8")
    kinds = re.search(r"const RECOMMENDATION_KINDS = {(.*?)};", analytics)
    assert kinds is not None and 'speed: "Speed"' in kinds[1]
    card = _function(analytics, "recommendationCard")
    assert '!recommendation.node_id ? el("span", { class: "muted" }, "whole workflow")' in card


def _applied(definition: Dict[str, Any], changes: List[Dict[str, Any]]) -> Dict[str, Any]:
    """What applyChanges of analytics.js makes of them."""
    analytics = (STATIC_DIR / "analytics.js").read_text(encoding="utf-8")
    source = (
        "function applyChanges(" + _function(analytics, "applyChanges").split("\n}\n")[0] + "\n}"
    )
    call = f"console.log(JSON.stringify(applyChanges({json.dumps(definition)}, {json.dumps(changes)})))"
    done = subprocess.run(
        ["node", "-e", f"{source}\n{call}"], capture_output=True, text=True, timeout=60, check=True
    )
    return json.loads(done.stdout)  # type: ignore[no-any-return]


@needs_node
def test_a_change_of_one_action_leaves_the_others_alone() -> None:
    """A newer version of the workflow may have other actions than the one that ran."""
    actions = [{"id": "ask_boss"}, {"id": "reject", "label": "No"}]
    definition: Dict[str, Any] = {
        "nodes": [{"node_id": "ask", "human_config": {"actions": actions}}, {"node_id": "tool"}]
    }
    applied = _applied(
        definition,
        [
            {"node_id": node_id, "path": f"human_config.actions.{name}.response_schema", "value": 1}
            for node_id, name in (("ask", "reject"), ("ask", "gone"), ("tool", "reject"))
        ],
    )
    ask, tool = applied["definition"]["nodes"]
    assert tool == {"node_id": "tool"}
    assert ask["human_config"]["actions"] == [actions[0], {**actions[1], "response_schema": 1}]
    assert applied["problems"] == [
        f"no human_config.actions.{name}.response_schema in this version"
        for name in ("gone", "reject")
    ]


@needs_node
def test_a_change_adds_to_a_list_or_removes_from_it() -> None:
    one, two = {"if_empty": "one"}, {"if_empty": "two"}
    path = "human_config.auto_reject"
    definition: Dict[str, Any] = {"nodes": [{"node_id": "ask", "human_config": {}}]}
    for change, entries, problems in [
        ({"add": one}, [one], []),
        ({"add": two}, [one, two], []),
        ({"remove": one}, [two], []),
        ({"remove": one}, [two], [f"no one in {path} in this version"]),
    ]:
        applied = _applied(definition, [{"node_id": "ask", "path": path, **change}])
        definition = applied["definition"]
        assert definition["nodes"][0]["human_config"]["auto_reject"] == entries
        assert applied["problems"] == problems


@needs_node
def test_a_change_merges_entries_into_an_object() -> None:
    """A category may have a dot in its name."""
    config = {"cases": {"a.b": "ask", "c": "ask"}}
    definition: Dict[str, Any] = {"nodes": [{"node_id": "check", "switch_config": config}]}
    changes = [
        {"path": "switch_config.cases", "merge": {"a.b": "pay", "c": None}},
        {"path": "switch_config.control.cases", "merge": {"a.b": "ask"}},
        {"path": "switch_config.control.share", "value": 0.2},
    ]
    applied = _applied(definition, [{"node_id": "check", **change} for change in changes])
    assert applied["problems"] == []
    assert applied["definition"]["nodes"][0]["switch_config"] == {
        "cases": {"a.b": "pay"},
        "control": {"cases": {"a.b": "ask"}, "share": 0.2},
    }


def test_workflow_analytics_kpis_sit_in_chart_columns() -> None:
    analytics = (STATIC_DIR / "analytics.js").read_text(encoding="utf-8")
    css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
    tab = _function(analytics, "renderWorkflowAnalytics")
    # KPI cards, the last naming the nodes getting worse
    assert 'class: "tiles chart-columns side-columns"' in tab
    for label in ("Finished runs", "Each point", "Version", "Steps getting worse"):
        assert f'tile("{label}"' in tab
    assert 't.direction === "worse"' in tab
    # The cards take the chart grid's columns
    grid = "grid-template-columns: repeat(auto-fill, minmax(var(--w-m), 1fr));"
    assert f".chart-grid {{ display: grid; {grid}" in css
    assert f".tiles.chart-columns {{ {grid}" in css
    # On wide windows the cards and the workflow's charts end in the actions' side column
    assert 'class: "chart-grid side-columns"' in tab
    assert ":is(.tiles, .chart-grid).side-columns { grid-template-columns: var(--columns); }" in css


def test_charts_are_kpi_cards() -> None:
    analytics = (STATIC_DIR / "analytics.js").read_text(encoding="utf-8")
    css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
    chart = _function(analytics, "lineChart")
    # One KPI card everywhere: the chart is a tile (label, value, note) with the chart below
    assert (
        'tile(title, latest ? [format(latest[key]), trendArrow(trends, key)] : "–", { note })'
        in chart
    )
    assert "<h4" not in chart and 'el("h4"' not in chart
    assert ".chart h4" not in css and ".chart p" not in css


def test_kpi_cards_are_consistent_across_pages() -> None:
    app = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    analytics = (STATIC_DIR / "analytics.js").read_text(encoding="utf-8")
    # The metric is the label, its scope the note: no "· 24 h" in labels
    assert "· 24 h" not in app
    # Every card has a note: tile() calls on the Runs list, run page, workflow and Analytics pages
    runs = _function(app, "renderList")
    for call in (
        'tile("Runs"',
        'tile("Success rate"',
        'tile("Waiting for a person"',
        'tile("p95 duration"',
    ):
        assert call in runs
    assert runs.count("note:") >= 4
    run = _function(app, "renderRun")
    assert '"none failed"' in run and "noComparison" in run
    # The workflow's stats are KPI cards on its Overview, not a line in the head
    assert "workflow-stats" not in _function(app, "workflowHead")
    tiles = _function(app, "workflowTiles")
    assert 'class: "tiles side-tiles"' in tiles
    for label in ("Last run", "Success rate", "p95 duration", "Steps"):
        assert f'tile("{label}"' in tiles
    assert "workflowTiles(definition, detail.file, recent)" in _function(app, "renderWorkflow")
    # The Analytics list has a KPI row
    overview = _function(analytics, "analyticsTiles")
    for label in ("Workflows", "Finished runs", "Getting worse", "Recommendations"):
        assert f'tile("{label}"' in overview
    assert "analyticsTiles(data.workflows)" in _function(analytics, "renderAnalyticsOverview")


def _plan_items(definition: Dict[str, Any]) -> Dict[str, Any]:
    plan = execution_plan(definition)
    return _lib(("planItems", [definition, plan]))[0]  # type: ignore[no-any-return]


@needs_node
def test_plan_items_follow_the_stages_and_nest_containers() -> None:
    definition = json.loads((EXAMPLES_DIR / "support_ticket_triage.json").read_text())
    plan = _plan_items(definition)
    assert (plan["oneByOne"], plan["stages"], plan["widest"]) == (False, 4, 3)
    items = {item["node_id"]: item for item in plan["items"]}
    assert len(items) == len(plan["items"]) == len(definition["nodes"])
    gather = items["gather_context"]
    assert gather["before"] == ["classify_ticket"]
    assert gather["after"] == ["assemble_context"]
    assert gather["beside"] == ["route_by_category", "check_urgency"]
    assert gather["note"] == "runs all 2"
    assert items["route_by_category"]["note"] == "one of 3"
    assert items["summarize_history"]["note"] == "repeats 1 step"
    assert items["find_articles"]["parent"] == "gather_context"
    assert (items["find_articles"]["stage"], items["find_articles"]["depth"]) == (2, 1)
    assert [i["node_id"] for i in plan["items"] if i["returns"]] == ["compose_reply"]


@needs_node
def test_plan_items_of_a_sequential_workflow_are_one_step_each() -> None:
    definition = {
        "execution_strategy": "sequential",
        "nodes": [
            {"node_id": "a", "node_type": "task", "error_handling": {"fallback_node": "spare"}},
            {"node_id": "spare", "node_type": "task"},
            {"node_id": "b", "node_type": "task"},
            # Depends on a node inside a: it waits for a
            {"node_id": "c", "node_type": "task", "dependencies": ["spare", "b"]},
        ],
    }
    plan = _plan_items(definition)
    assert (plan["oneByOne"], plan["stages"], plan["widest"]) == (True, 3, 1)
    items = {item["node_id"]: item for item in plan["items"]}
    assert items["a"]["note"] == "has a fallback"
    assert items["spare"]["fallback"] and items["spare"]["parent"] == "a"
    assert sorted(items["c"]["before"]) == ["a", "b"]
    assert items["c"]["stage"] == 3


@needs_node
def test_plan_items_put_nested_nodes_under_their_own_container() -> None:
    # The loop's body also names the nodes its conditional and switch run
    path = Path(__file__).resolve().parents[1] / "workflows" / "workflow_builder.json"
    items = _plan_items(json.loads(path.read_text()))["items"]
    assert len({item["node_id"] for item in items}) == len(items) == 32
    parents = {item["node_id"]: (item["parent"], item["depth"]) for item in items}
    assert parents["tool_selector"] == ("select_tools_if_available", 2)
    assert parents["rice_prompt_builder"] == ("route_to_prompt_builder", 2)
    assert parents["model_recommender"] == ("subtask_processing", 1)


@needs_node
def test_fingerprint_ignores_heartbeats() -> None:
    def run(beat: str, status: str = "suspended") -> Dict[str, Any]:
        return {"status": status, "heartbeat_at": beat, "children": [{"heartbeat_at": beat}]}

    first, beat, changed = _lib(
        ("fingerprint", [run("1")]),
        ("fingerprint", [run("2")]),
        ("fingerprint", [run("2", "running")]),
    )
    assert first == beat != changed


def test_chat_is_centered_scrolls_and_survives_redraws() -> None:
    app = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
    assert (
        ".chat > :is(h3, .thread, .composer) { max-width: var(--w-3xl); margin-inline: auto; }"
        in css
    )
    assert re.search(r"\.thread \{[^}]*max-height: 60vh; overflow-y: auto;", css)
    # Pages redraw only on a real change, and the run page puts the chat back after it
    assert "studioLib.fingerprint(data)" in _function(app, "route")
    run = _function(app, "renderRun")
    assert run.index("keepChat()") < run.index("  show(") < run.index("restoreChat()")
    # After a message is sent, the next question's message box takes the focus
    assert "chatSentIn = run.run_id" in _function(app, "chatPanel")
    assert "chatSentIn === newThread.dataset.run" in _function(app, "keepChat")


def test_thinking_bubble_moves_and_counts() -> None:
    app = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
    assert "thinkingBubble(" in _function(app, "chatPanel")
    assert "thinkingBubble(" in _function(app, "buildPanel")
    assert "setInterval(tickElapsed, 1000)" in app
    assert "@keyframes dot" in css and "prefers-reduced-motion" in css


def test_running_headline_has_the_thinking_dots() -> None:
    app = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    assert "movingDots()" in _function(app, "thinkingBubble")
    assert 'run.status === "running" ? movingDots() : null' in _function(app, "renderRun")


def test_editor_has_timeout_fields_for_the_workflow_and_its_nodes() -> None:
    app = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    assert "config.workflow_timeout = timeout" in _function(app, "workflowCard")
    assert "node.timeout = timeout" in _function(app, "nodeForms")


def test_editor_has_token_limit_fields_for_the_workflow_and_its_task_nodes() -> None:
    app = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    assert "token_budget: tokens" in _function(app, "workflowCard")
    assert "config.max_tokens = tokens" in _function(app, "nodeForms")


@contextmanager
def _serving(app: Any) -> Iterator[str]:
    """The app on a free local port, for a browser: its URL."""
    import uvicorn

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        while not server.started:
            time.sleep(0.05)
        yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(10)


_GRAPH_SCRIPT = r"""
const { chromium } = require("playwright");
const [url, pages, definition, shots] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const out = {};
  for (const [size, viewport] of Object.entries({ wide: { width: 1400, height: 900 }, phone: { width: 390, height: 800 } })) {
    const context = await browser.newContext({ viewport });
    await context.addInitScript((text) => localStorage.setItem("workflow-studio.draft",
      JSON.stringify({ text, name: "draft.json" })), definition);
    for (const [name, hash] of Object.entries(JSON.parse(pages))) {
      const page = await context.newPage();
      await page.goto(`${url}/#${hash}`);
      const drawing = page.locator(".diagram > svg.graph");
      await drawing.waitFor({ timeout: 10000 });
      await drawing.scrollIntoViewIfNeeded();
      const measure = () => page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => {
        const rect = (e) => { const { x, y, width, height } = e.getBoundingClientRect(); return { x, y, width, height }; };
        const svg = document.querySelector(".diagram > svg.graph");
        const canvas = svg.parentElement;
        done({
          svg: rect(svg), tools: rect(document.querySelector(".graph-tools")), canvas: { ...rect(canvas), width: canvas.clientWidth, height: canvas.clientHeight },
          scale: svg.getScreenCTM().a, nodes: [...svg.querySelectorAll(".nodes .node")].map(rect),
        });
      }))));
      const shot = (step) => shots && page.screenshot({ path: `${shots}/${size}-${name}-${step}.png` });
      const result = { fit: await measure() };
      await shot("fit");
      for (let i = 0; i < 3; i++) await page.getByRole("button", { name: "Zoom in" }).click();
      result.zoomed = await measure();
      await shot("zoomed");
      const canvas = await page.locator(".diagram:has(> svg.graph)").boundingBox();
      const [x, y] = [canvas.x + 6, canvas.y + canvas.height / 2]; // beside the graph: still the canvas
      await page.mouse.move(x, y);
      await page.mouse.down();
      await page.mouse.move(x + 50, y + 30, { steps: 3 });
      await page.mouse.up();
      result.panned = await measure();
      await page.getByRole("button", { name: "Fit" }).click();
      result.again = await measure();
      out[`${size} ${name}`] = result;
      await page.close();
    }
    await context.close();
  }
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@needs_browser
def test_graphs_zoom_and_pan_on_the_whole_canvas(tmp_path: Path) -> None:
    """On every page with a graph the drawing fills its canvas, so zooming in cuts nothing off."""
    with _inbox_app(tmp_path / "status.json") as client:
        run_id = _start_approval(client)
        [escalation] = _wait_for(
            lambda: client.get("/api/escalations?status=open").json()["escalations"]
        )
        pages = {
            "editor": "/create",
            "workflow": "/workflows/support_ticket_triage.json",
            "run": f"/runs/{run_id}",
            "inbox": f"/escalations/{escalation['escalation_id']}",
        }
        definition = (EXAMPLES_DIR / "simple_sequential_workflow.json").read_text("utf-8")
        shots = os.environ.get("STUDIO_SHOTS", "")
        with _serving(client.app) as url:
            done = subprocess.run(
                ["node", "-e", _GRAPH_SCRIPT, url, json.dumps(pages), definition, shots],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
    assert done.returncode == 0, done.stderr
    results = json.loads(done.stdout)
    assert len(results) == 8
    for page, steps in results.items():
        fit, zoomed, panned = steps["fit"], steps["zoomed"], steps["panned"]
        for step in steps.values():  # never smaller than its canvas, whatever the zoom
            assert step["svg"]["width"] >= step["canvas"]["width"] - 1, page
            assert step["svg"]["height"] >= step["canvas"]["height"] - 1, page
        assert zoomed["svg"] == fit["svg"], page
        assert 0.59 <= fit["scale"] <= 1.001, page
        assert zoomed["scale"] == pytest.approx(fit["scale"] * 1.25**3, rel=0.01), page
        tools = fit["tools"]  # on the canvas, but never over the fitted graph
        assert abs(tools["y"] - fit["svg"]["y"]) <= 1, page
        assert all(node["y"] >= tools["y"] + tools["height"] - 1 for node in fit["nodes"]), page
        for node in fit["nodes"]:  # Fit shows the whole graph
            for axis, size in (("x", "width"), ("y", "height")):
                start = node[axis] - fit["svg"][axis]
                assert start >= -1 and start + node[size] <= fit["svg"][size] + 1, page
        moved = [panned["nodes"][0][a] - zoomed["nodes"][0][a] for a in ("x", "y")]
        assert moved == pytest.approx([50, 30], abs=1), page
        assert steps["again"]["scale"] == pytest.approx(fit["scale"]), page


def _style() -> tuple[str, str]:
    """style.css without comments: its tokens (the font faces and :root blocks) and its rules."""
    css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
    tokens, start, rules = css.partition("\n* { box-sizing")
    return tokens, start + rules


def test_every_size_and_colour_is_a_token() -> None:
    """Below its token block, style.css states no size, line, weight or colour itself."""
    tokens, rules = _style()
    assert ":root" in tokens and ":root {" not in rules
    rules = re.sub(r"@media [^{]+", "", rules)  # media queries can't read tokens
    rules = re.sub(r"\* [\d.]+px", "", rules)  # a number of the drawing made a length
    raw = r"[\d.]+px|#[0-9a-fA-F]{3,8}\b|(?:rgb|hsl)a?\(|font-weight: \d|stroke-width: [\d.]"
    found = [line.strip() for line in rules.splitlines() if re.search(raw, line)]
    assert found == []


def test_every_icon_is_defined_once_in_icons_js() -> None:
    icons_js = (STATIC_DIR / "icons.js").read_text(encoding="utf-8")
    index = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    scripts = {
        p.name: p.read_text(encoding="utf-8")
        for p in STATIC_DIR.glob("*.js")
        if p.name != "icons.js"
    }
    defined = re.findall(r'^  (\w+): "([^"]+)",$', icons_js, re.M)
    names = {name for name, _ in defined}
    assert len(names) == len(defined) == len({path for _, path in defined})  # no drawing twice
    # index.html only names its icons, the logo and the Workflows section the same one
    in_page = re.findall(r'data-icon="(\w+)"', index)
    assert len(in_page) == index.count("<svg") == index.count("></svg>")
    assert in_page.count("workflow") == 2
    code = "".join(scripts.values())
    assert set(in_page) | set(re.findall(r'\bicon\("(\w+)"\)', code)) <= names
    code += "".join(f'"{name}"' for name in re.findall(r"\$\{ICONS\.(\w+)\}", icons_js))
    assert [name for name in sorted(names - set(in_page)) if f'"{name}"' not in code] == []
    # Each node type has one, by its name
    [types] = re.findall(r"^const NODE_TYPES = (\[.*\]);", scripts["app.js"], re.M)
    assert set(json.loads(types)) <= names
    # No icon of their own in the scripts (graph.js maps the diagram's emoji to the icon)
    for name in scripts.keys() - {"graph.js"}:
        assert not re.search("<svg|[▸▾↗\U0001f300-\U0001faff]", scripts[name]), name


def test_every_upload_has_the_shared_icon() -> None:
    code = "".join(p.read_text(encoding="utf-8") for p in STATIC_DIR.glob("*.js"))
    assert code.count('{ type: "file"') == 1  # files are only chosen through pickFile
    uploads = code.count("pickFile(") - code.count("function pickFile(")
    assert uploads == code.count('icon("upload")') == 2  # a whole JSON or BPMN text, and a field


_ICON_SCRIPT = r"""
const { chromium } = require("playwright");
const [url, definition] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const out = {};
  const context = await browser.newContext({ viewport: { width: 1400, height: 900 } });
  await context.addInitScript((text) => localStorage.setItem("workflow-studio.draft",
    JSON.stringify({ text, name: "draft.json" })), definition);
  const page = await context.newPage();
  const sizes = (selector) => page.evaluate((s) => [...new Set([...document.querySelectorAll(s)]
    .map((e) => e.getBoundingClientRect()).map((r) => `${r.width}x${r.height}`))], selector);
  await page.goto(`${url}/#/create?start`);
  await page.locator(".start-icon svg").first().waitFor();
  out.start = await sizes(".start-icon svg");
  out.help = await sizes("#help svg");
  out.theme = await sizes("#theme svg.system");
  out.settings = await sizes(".bar-side [data-section=settings] svg");
  await page.setViewportSize({ width: 390, height: 800 });
  out.phone = await sizes("header nav > a svg");
  await page.setViewportSize({ width: 1400, height: 900 });
  await page.goto(`${url}/#/create`);
  await page.locator("svg.graph svg.mark").first().waitFor();
  out.history = await sizes(".editor-history svg");
  out.button = await sizes(".editor-actions svg");
  out.marks = await page.locator("svg.graph svg.mark").count();
  // The marker and its label sit side by side, inside the node
  out.fits = await page.evaluate(() => [...document.querySelectorAll("svg.graph .nodes g.node:has(svg.mark)")].every((g) => {
    const [box, mark, text] = ["rect", "svg.mark", "text"].map((s) => g.querySelector(s).getBoundingClientRect());
    return box.left < mark.left && mark.right < text.left && text.right < box.right;
  }));
  const chevron = () => page.evaluate(() => getComputedStyle(document.querySelector(".create-details > summary"), "::before").transform);
  const closed = await chevron();
  await page.locator(".create-details > summary").click();
  out.turns = closed !== "none" && await chevron() === "none";
  out.more = await page.evaluate(() => getComputedStyle(document.querySelector("nav .more > summary"), "::before").content);
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@needs_browser
def test_icons_have_the_size_of_their_place(tmp_path: Path) -> None:
    definition = (EXAMPLES_DIR / "reply_approval.json").read_text("utf-8")
    with _inbox_app(tmp_path / "status.json") as client, _serving(client.app) as url:
        done = subprocess.run(
            ["node", "-e", _ICON_SCRIPT, url, definition],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {
        "start": ["20x20"],  # --icon-l
        "phone": ["20x20"],
        "help": ["16x16"],  # --icon: a button of only an icon
        "theme": ["16x16"],
        "history": ["16x16"],
        "settings": ["16x16"],
        "button": ["14x14"],  # --icon-s: beside a label
        "marks": 2,  # the LLM task's bubble and the human node's person
        "fits": True,
        "turns": True,
        "more": "none",  # a menu: no chevron
    }


def test_tokens_are_defined_and_used() -> None:
    tokens, rules = _style()
    scripts = "".join(p.read_text(encoding="utf-8") for p in STATIC_DIR.glob("*.js"))
    defined = set(re.findall(r"(--[\w-]+):", tokens))
    used = set(re.findall(r"var\((--[\w-]+)", tokens + rules))
    set_elsewhere = set(re.findall(r"(--[\w-]+)[:\"]", rules + scripts))
    assert used - defined - set_elsewhere == set()
    assert defined - used - set(re.findall(r'getPropertyValue\("(--[\w-]+)"', scripts)) == set()
    # The dark theme sets every colour the light one does
    light, dark = (
        set(
            re.findall(
                r"(--[\w-]+):", tokens.split(f':root[data-theme="{theme}"] {{')[1].split("\n}")[0]
            )
        )
        for theme in ("light", "dark")
    )
    assert light == dark


def test_the_more_menu_is_opaque_and_not_clipped() -> None:
    """In the header --surface is transparent: the menu's light text needs the bar's colour."""
    _, rules = _style()
    [menu] = re.findall(r"^\.more-menu \{(.*?)\}", rules, re.M | re.S)
    assert "background: var(--bar);" in menu
    assert (
        "header nav { overflow: visible; }" in rules
    )  # small screens' navs scroll, which clips it


def test_the_page_names_the_bar_colour_of_each_theme() -> None:
    """The browser's own bar takes the top bar's colour (a meta tag can't read tokens)."""
    bars = re.findall(r"--bar: (#\w+)", _style()[0])
    index = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert re.findall(r'name="theme-color" content="(#\w+)"', index) == bars


_LAYOUT_SCRIPT = r"""
const { chromium } = require("playwright");
const [url, run] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const open = async (width, hash, ready) => {
    const page = await browser.newPage({ viewport: { width, height: 900 } });
    await page.goto(`${url}/#${hash}`);
    await page.locator(ready).first().waitFor({ timeout: 10000 });
    return page;
  };
  const workflow = "/workflows/support_ticket_triage.json";
  const out = {};
  let page = await open(390, run, ".side-actions button");
  out.phoneOverflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  page = await open(1400, run, ".side-tiles .tile");
  out.tileRows = await page.evaluate(() =>
    new Set([...document.querySelectorAll(".side-tiles .tile")].map((e) => e.getBoundingClientRect().y)).size);
  out.actions = await page.evaluate(() => [...document.querySelectorAll(".side-actions > *")]
    .map((e) => [e.textContent, e.classList.contains("primary"), e.getBoundingClientRect().y]));
  out.cause = await page.locator(".hero-text .error").textContent();
  // Every section starts at one left edge, and its controls share a height
  out.edges = {};
  out.heights = {};
  for (const hash of ["/", "/workflows", "/inbox", "/analytics", "/schedules", "/schedules/new", "/logs", "/schemas", "/settings", workflow, run]) {
    page = await open(1400, hash, "main h1");
    await page.locator("main > :nth-child(2)").waitFor({ state: "attached" });
    out.edges[hash] = await page.evaluate(() => document.querySelector("main h1").closest("main > *").getBoundingClientRect().x);
    out.heights[hash] = await page.evaluate(() => [...document.querySelectorAll(
      "main :is(a.button, button:not(.link, .tab, .icon, .run-cta), .chip, select, input:not([type=checkbox]))")].filter((e) => !e.closest(".menu-items"))
      .map((e) => [e.textContent || e.className, e.getBoundingClientRect().height]).filter(([, height]) => height));
    await page.close();
  }
  // The templates sit on the start cards' columns and share one height, at every width
  out.templates = [];
  for (const width of [390, 800, 1110, 1241, 1440, 1920]) {
    page = await open(width, "/create?start", ".start-card");
    const boxes = (selector) => page.evaluate((s) => [...document.querySelectorAll(s)]
      .map((e) => e.getBoundingClientRect()).map(({ x, width, height }) => ({ x, width, height })), selector);
    const columns = (list) => String([...new Set(list.map((b) => `${Math.round(b.x)}+${Math.round(b.width)}`))].sort());
    const cards = await boxes(".start-card");
    await page.locator("a.start-card", { hasText: "Start from a template" }).click();
    await page.locator("button.template").first().waitFor();
    const templates = await boxes("button.template");
    out.templates.push([templates.length, columns(templates) === columns(cards) && page.url().endsWith("#/create/templates"),
      Math.max(...templates.map((b) => b.height)) - Math.min(...templates.map((b) => b.height)) < 1]);
    await page.close();
  }
  // Wide windows: what a page shows starts on its four equal columns (or a half of one), or, in the side
  // column, on an even share of it
  out.offGrid = [];
  for (const [hash, ready] of [["/", "td"], ["/workflows", "td"], ["/schemas", "td"], ["/logs", "td"], ["/schedules", "h1"],
    ["/inbox", ".toolbar .chips"], ["/create?start", ".start-card"], ["/create/templates", ".template"], ["/create/json", ".draft"], ["/create/bpmn", ".draft"], ["/settings", ".settings"], ["/analytics", "h1"], [run, ".side-tiles .tile"]]) {
    for (const width of [1241, 1399, 1400, 1920]) {
      page = await open(width, hash, ready);
      out.offGrid.push(...await page.evaluate(({ hash, width }) => {
        const main = document.querySelector("main");
        const style = getComputedStyle(main);
        const left = main.getBoundingClientRect().x + parseFloat(style.paddingLeft);
        const right = main.getBoundingClientRect().right - parseFloat(style.paddingRight);
        const pitch = (right - left + 16) / 4;
        const side = left + 3 * pitch;
        const lines = [0, 0.5, 1, 1.5, 2, 2.5].map((n) => left + n * pitch);
        for (const of of [1, 2, 3]) for (let i = 0; i < of; i++) lines.push(side + (i * pitch) / of);
        const text = (e) => e.getBoundingClientRect().x + parseFloat(getComputedStyle(e).paddingLeft);
        const starts = [
          ...[...document.querySelectorAll("table:has(> colgroup.grid) th:not(:first-child)")].map((e) => [e.textContent, text(e)]),
          ...[...document.querySelectorAll("main > .toolbar > :is(select, .chips, .list-search), main > .tiles > *, .start-card, .settings, " +
            ".page-head > .page-actions, .side-actions, .panel-slot, .brand, .bar-side, .start-more :is(.btn-group, textarea, .create-actions > button), .template")].map((e) => [e.className || e.tagName, e.getBoundingClientRect().x]),
        ];
        for (const list of document.querySelectorAll(".table-scroll")) { // nothing of a list is cut off
          if (list.scrollWidth > list.clientWidth) starts.push(["list too wide", list.scrollWidth]);
        }
        for (const e of document.querySelectorAll( // each is one column wide
          "main > .tiles.side-tiles > *, .start-card, .side-actions, .panel-slot, .bar-side")) {
          const { width } = e.getBoundingClientRect();
          if (Math.abs(width - (pitch - 16)) > 1.1) starts.push([`${e.className} width`, width]);
        }
        for (const e of document.querySelectorAll("header > *, .bar-side > *, main :is(button:not(.log-message), a.button)")) { // nor a label (a log message is, on purpose)
          if (e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).display !== "inline") starts.push([`${e.textContent} cut off`, e.scrollWidth]);
        }
        // The sections show their names, and the Inbox ends the third column, also with many items
        document.getElementById("inbox-count").textContent = "12";
        const end = document.querySelector("nav [data-section=inbox]").getBoundingClientRect().right;
        if (Math.abs(end - (side - 16)) > 1.1) starts.push(["the Inbox's end", end]);
        if (getComputedStyle(document.querySelector("header nav a")).fontSize === "0px") starts.push(["no section names", 0]);
        const [more, inbox] = ["details.more", "[data-section=inbox]"].map((s) => document.querySelector(`header nav ${s}`).getBoundingClientRect());
        if (more.right > inbox.left) starts.push(["More overlaps the Inbox", more.right]);
        const over = document.documentElement.scrollWidth - innerWidth;
        if (over > 0) starts.push(["page too wide", over]);
        return starts.filter(([, x]) => !lines.some((line) => Math.abs(line - x) < 1.1)).map(([name, x]) => [hash, width, name, x]);
      }, { hash, width }));
      await page.close();
    }
  }
  page = await open(900, workflow, ".page-title");
  out.titleWidth = await page.evaluate(() => document.querySelector(".page-title").getBoundingClientRect().width);
  page = await open(1400, "/create?start", ".start-card");
  await page.getByText("Blank canvas").click();
  await page.locator(".inspector textarea").first().waitFor();
  out.editor = await page.evaluate(() => {
    const style = (e) => { const s = getComputedStyle(e); return [s.paddingLeft, s.fontSize]; };
    return {
      input: style(document.querySelector(".inspector input")),
      textarea: style(document.querySelector(".inspector textarea")),
      types: [...document.querySelectorAll('.palette[role="toolbar"] button')].map((e) => e.textContent),
    };
  });
  // Undo and Redo span the graph's Copy as Mermaid below them, on the bar's one line
  // The tools sit on the canvas, which shows the whole graph below them (fitted a moment after it is drawn)
  await page.locator(".editor-canvas svg.graph g.node").first().waitFor();
  const canvas = () => {
    const box = (e) => e.getBoundingClientRect();
    const [tools, svg] = [".graph-tools", "svg.graph"].map((s) => box(document.querySelector(`.editor-canvas ${s}`)));
    return [svg.top < tools.top + 1.6, [...document.querySelectorAll(".editor-canvas g.node")]
      .every((node) => box(node).top >= tools.bottom - 1 && box(node).bottom <= svg.bottom + 1)];
  };
  await page.waitForFunction(`(${canvas})().every(Boolean)`).catch(() => {}); // if never: the assertion shows which
  out.canvas = await page.evaluate(canvas);
  out.history = [];
  await page.locator(".editor-canvas .graph-tools > button").waitFor();
  for (const width of [1241, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    out.history.push(await page.evaluate(() => {
      const box = (selector) => document.querySelector(selector).getBoundingClientRect();
      const [history, copy, actions] = [".editor-history", ".editor-canvas .graph-tools > button", ".editor-actions"].map(box);
      return [Math.abs(history.left - copy.left) < 1.6, Math.abs(history.right - copy.right) < 1.6, history.y === actions.y];
    }));
  }
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


class _FailingClient:
    """Every model call fails, so runs end failed and can be resumed."""

    def __init__(self) -> None:
        def create(**_: Any) -> Any:
            raise RuntimeError("the model is overloaded")

        self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))


@needs_browser
def test_page_layouts(tmp_path: Path) -> None:
    app = create_app(
        tmp_path / "status.json", EXAMPLES_DIR, llm_client=_FailingClient(), default_model="m"
    )
    with TestClient(app) as client:
        response = _start(client, "support_ticket_triage.json", input={"ticket": "Hi"})
        run_id = response.json()["run_id"]
        assert _finished(client, run_id, timeout=30)["status"] == "failed"
        logging.getLogger("tyrocraft.tests").error("A message longer than its line. " * 50)
        with _serving(app) as url:
            done = subprocess.run(
                ["node", "-e", _LAYOUT_SCRIPT, url, f"/runs/{run_id}"],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
    assert done.returncode == 0, done.stderr
    layout = json.loads(done.stdout)
    assert layout["phoneOverflow"] <= 0  # a failed run's actions wrap
    assert layout["tileRows"] == 1
    assert layout["cause"] == "the model is overloaded"
    resume, resume_from, rerun = layout["actions"]
    assert resume[:2] == ["Resume", True]
    assert (resume_from[:2], rerun[:2]) == (["Resume from…", False], ["Re-run", False])
    assert resume[2] < resume_from[2] == rerun[2]  # the alternatives share a row
    assert len(set(layout["edges"].values())) == 1, layout["edges"]
    assert layout["offGrid"] == []
    count = 2 * len(list(EXAMPLES_DIR.glob("*.json")))  # the same files as yours and prebuilt
    assert layout["templates"] == [[count, True, True]] * 6
    for page, controls in layout["heights"].items():
        # 28: a segment inside its 32 px control
        assert [c for c in controls if c[1] not in (28, 32)] == [], page
    assert layout["titleWidth"] > 800  # the actions go below it
    assert layout["canvas"] == [True, True]
    assert layout["history"] == [[True, True, True]] * 2
    editor = layout["editor"]
    assert editor["textarea"] == editor["input"]
    assert all(label[0].isupper() for label in editor["types"])


_PLAN_SCRIPT = r"""
const { chromium } = require("playwright");
const [url, shots] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1400, height: 900 } });
  const out = { errors: [] };
  page.on("pageerror", (error) => out.errors.push(String(error)));
  const shot = (name) => shots && page.screenshot({ path: `${shots}/${name}.png`, fullPage: true });
  const list = page.locator(".plan-list");
  const node = (name) => list.locator(".plan-node").filter({ hasText: name });
  const names = () => list.locator(".plan-name").allTextContents();
  const roles = () => list.evaluate((e) => Object.fromEntries([...e.querySelectorAll(".plan-role")]
    .map((role) => [role.closest("li").querySelector(".plan-name").textContent, role.textContent])));
  const panel = page.locator(".plan .node-panel");
  await page.goto(`${url}/#/workflows/support_ticket_triage.json?tab=plan`);
  await list.waitFor();
  out.tiles = await page.locator(".tiles .tile-value").allTextContents();
  out.closed = await names();
  out.icons = await list.locator(".plan-node > svg.i").count();
  await node("gather_context").click();
  out.roles = await roles();
  out.focus = await page.evaluate(() => document.activeElement.dataset.focus);
  await shot("plan");
  await panel.getByRole("button", { name: "find_articles" }).click(); // opens its container
  out.opened = await names();
  out.inner = await panel.locator("h3").textContent();
  const toggle = page.getByRole("button", { name: "gather_context: runs all 2" });
  out.expanded = await toggle.getAttribute("aria-expanded");
  await shot("plan-inner");
  await toggle.click();
  out.closedAgain = await names();
  await page.setViewportSize({ width: 390, height: 800 });
  out.phoneOverflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  await shot("plan-phone");
  await page.setViewportSize({ width: 1400, height: 900 });
  await page.goto(`${url}/#/workflows/simple_sequential_workflow.json?tab=plan`);
  await page.getByText("Step 3").waitFor();
  out.sequential = [await page.locator(".tiles .tile-label").allTextContents(), await page.getByText("Runs at the same time").count()];
  await shot("plan-sequential");
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@needs_browser
def test_the_plan_shows_what_a_node_waits_for(tmp_path: Path) -> None:
    app = create_app(tmp_path / "status.json", EXAMPLES_DIR)
    with _serving(app) as url:
        done = subprocess.run(
            ["node", "-e", _PLAN_SCRIPT, url, os.environ.get("STUDIO_SHOTS", "")],
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["errors"] == []
    assert out["tiles"] == ["4", "3", "15", "compose_reply"]
    assert len(out["closed"]) == 7 and "find_articles" not in out["closed"]
    assert out["icons"] == 7  # each node has its type's icon, as in the graph
    assert out["roles"] == {
        "classify_ticket": "before",
        "assemble_context": "after",
        "compose_reply": "after",
    }
    assert out["focus"] == "select:gather_context"
    assert out["inner"] == "find_articles" and "find_articles" in out["opened"]
    assert out["expanded"] == "true"
    assert out["closedAgain"] == out["closed"]
    assert out["phoneOverflow"] <= 0
    labels, beside = out["sequential"]
    assert labels[0] == "Steps" and beside == 0


_SCHEDULE_SCRIPT = r"""
const { chromium } = require("playwright");
const [url, shots] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1400, height: 900 } });
  const out = { errors: [] };
  page.on("pageerror", (error) => out.errors.push(String(error)));
  const form = page.locator(".settings-card");
  const button = (name) => form.getByRole("button", { name });
  const open = page.locator(".page-actions").getByRole("link", { name: "New schedule" });
  const cron = form.getByPlaceholder("0 9 * * 1-5");
  const hash = () => page.evaluate(() => location.hash);
  const shot = (name) => shots && page.screenshot({ path: `${shots}/${name}.png` });
  await page.goto(`${url}/#/schedules`);
  await page.locator(".empty").waitFor();
  out.atFirst = await page.locator("main textarea").count();
  await open.click();
  const every = form.getByLabel("How often");
  await every.waitFor();
  out.new = [await hash(), await page.locator(".breadcrumb").textContent(), await page.locator("nav a.active").textContent()];
  await form.getByRole("link", { name: "Cancel" }).click();
  await page.locator(".empty").waitFor();
  await page.goBack();
  await form.getByLabel("Workflow", { exact: true }).selectOption({ index: 1 });
  // The example input, once loaded: a form of the workflow's input schema, or its JSON
  await page.locator(".input-editor .run-input-form textarea").first().waitFor();
  out.inputLabels = await page.locator(".input-editor .field label").allTextContents();
  await form.getByRole("radio", { name: "JSON" }).click();
  out.inputJson = JSON.parse(await page.getByLabel("Workflow input (JSON)").inputValue());
  await form.getByRole("radio", { name: "Form" }).click();
  await every.selectOption("custom");
  await cron.fill("nonsense");
  await button("Create schedule").click();
  await form.locator(".error:not(.field-note), .problem").first().waitFor(); // a refused schedule keeps the form
  await cron.fill("0 9 * * 1-5");
  await shot("schedule-new");
  await button("Create schedule").click();
  await page.locator("td.row-action").waitFor();
  out.afterCreate = await hash();
  await shot("schedule-list");
  await page.locator("td.row-action").getByRole("link", { name: "Edit" }).click();
  await every.waitFor();
  await page.reload(); // the form has its own address
  await every.waitFor();
  out.edited = [await page.locator("h1").textContent(), await cron.inputValue(), await every.inputValue()];
  await every.selectOption("custom");
  await cron.fill("0 8 * * *");
  await button("Save").click();
  await page.locator("td code", { hasText: "0 8 * * *" }).waitFor();
  out.afterSave = await hash();
  await page.goto(`${url}/#/schedules/gone`);
  out.gone = await page.locator("main .error").textContent();
  await page.setViewportSize({ width: 390, height: 740 });
  await page.goto(`${url}/#/schedules/new`);
  await every.waitFor();
  out.phoneOverflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  await shot("schedule-phone");
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@needs_browser
def test_schedules_are_created_and_edited_on_their_own_page(tmp_path: Path) -> None:
    app = create_app(
        tmp_path / "status.sqlite",
        EXAMPLES_DIR,
        llm_client=_FailingClient(),
        default_model="m",
        schedule_interval_seconds=None,
    )
    with TestClient(app) as client, _serving(app) as url:
        client.get("/api/schedules").raise_for_status()  # creates the store
        done = subprocess.run(
            ["node", "-e", _SCHEDULE_SCRIPT, url, os.environ.get("STUDIO_SHOTS", "")],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["errors"] == []
    assert out["atFirst"] == 0  # the list has no form
    assert out["new"] == ["#/schedules/new", "Schedules/New schedule", "Schedules"]
    assert out["edited"] == ["Edit schedule", "0 9 * * 1-5", "weekdays"]
    assert out["inputLabels"] and isinstance(out["inputJson"], dict) and out["inputJson"]
    assert out["afterCreate"] == out["afterSave"] == "#/schedules"
    assert "no such schedule" in out["gone"]
    assert out["phoneOverflow"] <= 0


_ANALYTICS_SCRIPT = r"""
const { chromium } = require("playwright");
const [url] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1400, height: 900 } });
  const out = { errors: [] };
  page.on("pageerror", (error) => out.errors.push(String(error)));
  await page.goto(`${url}/#/analytics/single_task_summary`);
  const row = page.locator(".analytics-nodes tbody tr").first();
  const name = row.locator("button");
  await name.waitFor();
  out.columns = await page.locator(".analytics-nodes thead th").allTextContents();
  out.cells = await row.locator("td").allTextContents();
  out.lines = await row.locator("svg.sparkline").count();
  out.closed = await page.locator(".node-details").count();
  await name.press("Enter");
  await page.locator(".node-analysis table.errors").waitFor();
  out.open = await name.getAttribute("aria-expanded");
  out.focused = await name.evaluate((e) => e === document.activeElement);
  out.charts = await page.locator(".node-details .tile-label").allTextContents();
  out.example = await page.locator(".node-analysis td.example").first().textContent();
  out.lessons = await page.locator(".lessons-answer").allTextContents(); // the step's, the workflow's
  await row.locator("td.metric").first().click();
  out.closedAgain = await page.locator(".node-details").count();
  await page.setViewportSize({ width: 390, height: 844 });
  out.overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@needs_browser
def test_analytics_has_a_row_per_node_that_opens_its_charts(tmp_path: Path) -> None:
    app = create_app(
        tmp_path / "status.json", EXAMPLES_DIR, llm_client=_FailingClient(), default_model="m"
    )
    workflow = json.loads((EXAMPLES_DIR / "single_task_summary.json").read_text(encoding="utf-8"))
    example = workflow["workflow_input"]["examples"][0]
    with TestClient(app) as client:
        for _ in range(10):  # a window
            run_id = _start(client, "single_task_summary.json", input=example).json()["run_id"]
            assert _finished(client, run_id, timeout=30)["status"] == "failed"
        with _serving(app) as url:
            done = subprocess.run(
                ["node", "-e", _ANALYTICS_SCRIPT, url],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["errors"] == []
    # No column for lessons: no node has any
    assert out["columns"][:4] == ["Step", "Executions", "Failure rate", "First-pass rate"]
    assert "Lessons used (mean)" not in out["columns"]
    assert out["cells"][1:4] == ["10", "100%", "0%"]
    assert out["lines"] >= 2
    assert (out["closed"], out["open"], out["closedAgain"]) == (0, "true", 0)
    assert out["focused"]
    assert out["charts"][:2] == ["Failure rate", "First-pass rate"]
    assert out["example"] == "the model is overloaded"
    # Nothing was learned, as no answer was invalid: both say so
    assert out["lessons"] == [f"No answer. {NO_ANSWER['no_lessons']}"] * 2
    assert out["overflow"] <= 0


_ANSWER_SCRIPT = r"""
const { chromium } = require("playwright");
const [url, run, shots] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1400, height: 900 } });
  await page.addInitScript(() => localStorage.setItem("workflow-studio.responder", "kim"));
  const out = { asked: [], posts: 0 };
  // The Inbox's severity filter goes with the status filter, and into the address
  await page.goto(`${url}/#/inbox`);
  const severity = page.getByRole("navigation", { name: "Severity" });
  out.severities = [];
  for (const level of ["Low", "Medium", "Medium"]) { // the second click on Medium shows all again
    const shown = await severity.getByText(level).getAttribute("aria-current");
    await severity.getByText(level).click();
    await severity.locator(shown ? ":scope:not(:has(.on))" : `.on >> text=${level}`).waitFor();
    out.severities.push([await page.locator("main tbody tr").count(), await page.locator("main .empty").allTextContents()]);
  }
  page.on("request", (request) => { if (request.url().endsWith("/resolve")) out.posts++; });
  const answers = () => page.evaluate(() => [...document.querySelectorAll(".answer-actions button")]
    .map((e) => [e.textContent, e.className]));
  const reject = page.locator(".answer-actions button", { hasText: "Reject" });
  await page.goto(`${url}/#/runs/${run}`);
  await reject.waitFor();
  out.onRun = await answers();
  out.runActions = await page.locator(".side-actions > *").allTextContents();
  await page.getByText("Open in Inbox").click();
  await page.locator(".question-layout").waitFor();
  out.inInbox = await answers();
  out.beside = await page.evaluate(() => document.querySelector(".question-layout .panel-slot").getBoundingClientRect().x
    > document.querySelector(".question-layout section.answer").getBoundingClientRect().right);
  // The question and its facts end on one line; the graph's tools fill the side column
  out.aligned = await page.evaluate(() => {
    const box = (selector) => document.querySelector(selector).getBoundingClientRect();
    return [Math.abs(box("section.answer").bottom - box(".node-panel").bottom) < 1,
      Math.abs(box(".graph-tools > .btn-group").left - box(".node-panel").left) < 1.6];
  });
  out.contextForm = await page.locator(".answer > .value-form > fieldset > .field, .answer > .value-form > fieldset > fieldset").count();
  if (shots) await page.screenshot({ path: `${shots}/inbox-form.png` });
  out.events = await page.locator("table.history tbody tr").first().locator("td").allTextContents();
  // The edit form starts from the drafted reply; what is typed survives closing the form
  const edit = page.locator(".answer-actions button", { hasText: "Edit and approve" });
  const reply = page.locator(".response-form textarea");
  out.context = await page.evaluate(async () => (await (await fetch(
    `api/escalations/${location.hash.split("/").pop()}`)).json()).context);
  await edit.click();
  out.prefilled = [await reply.inputValue(), await page.locator(".response-form .muted").allTextContents()];
  await reply.fill("Better");
  await page.locator(".response-form button", { hasText: "Cancel" }).click();
  await edit.click();
  out.edited = await reply.inputValue();
  page.once("dialog", (dialog) => { out.asked.push(dialog.message()); dialog.dismiss(); });
  await reject.click(); // its form, for an optional reason
  const submit = page.locator(".response-form button", { hasText: "Submit: Reject" });
  await submit.click();
  out.postsDismissed = out.posts;
  page.once("dialog", (dialog) => { out.asked.push(dialog.message()); dialog.accept(); });
  await submit.click();
  await page.getByText("kim chose").waitFor();
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@needs_browser
def test_answers_that_fail_the_node_stand_apart_and_ask_first(tmp_path: Path) -> None:
    with _inbox_app(tmp_path / "status.json") as client:
        run_id = _start_approval(client)
        _open_escalation(client, run_id)
        with _serving(client.app) as url:
            done = subprocess.run(
                ["node", "-e", _ANSWER_SCRIPT, url, run_id, os.environ.get("STUDIO_SHOTS", "")],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        assert done.returncode == 0, done.stderr
        assert _finished(client, run_id)["status"] == "failed"
    out = json.loads(done.stdout)
    answers = [["Approve", "primary"], ["Edit and approve", ""], ["Reject", "danger"]]
    assert out["onRun"] == out["inInbox"] == answers
    assert out["runActions"] == ["Cancel run", "Re-run"]
    assert out["severities"] == [[0, ["Nothing here with low severity."]], [1, []], [1, []]]
    assert out["beside"]
    assert out["aligned"] == [True, True]
    assert out["events"][1:] == ["created", "", ""]
    assert out["context"]["reply"]
    assert out["contextForm"] == len(out["context"])  # a read-only form, a field for each
    assert out["prefilled"] == [out["context"]["reply"], ["Filled in from the context: reply"]]
    assert out["edited"] == "Better"
    assert len(out["asked"]) == 2 and "fails the step review_reply" in out["asked"][0]
    assert (out["postsDismissed"], out["posts"]) == (0, 1)


# A studio; POST /log?count=n logs n numbered entries, before the first an error
_LOG_SERVER = """
import itertools, logging, socket, sys
import uvicorn
from tyrocraft.core.dependency_graph import execution_plan  # noqa: E402
from tyrocraft.studio import create_app

app = create_app(sys.argv[1], schedule_interval_seconds=None, login=False)
logger = logging.getLogger("tyrocraft.tests.log_page")
written = itertools.count(1)

def request():
    logger.info("Request options: %s", {"messages": [{"content": "long " * 400}], "files": None})

def log(count: int):
    for n in itertools.islice(written, count):
        if n == 1:
            try:
                raise OSError("database is locked")
            except OSError:
                logger.exception("could not claim a job")
        logger.info("entry %d", n)

for path, logs in (("/log", log), ("/request", request)):
    app.router.add_api_route(path, logs, methods=["POST"])
    app.router.routes.insert(0, app.router.routes.pop())  # before the static files
sock = socket.socket()
sock.bind(("127.0.0.1", 0))
sock.listen()
print(sock.getsockname()[1], flush=True)
uvicorn.Server(uvicorn.Config(app, log_level="warning")).run(sockets=[sock])
"""

_LOG_SCRIPT = r"""
const { chromium } = require("playwright");
const [url, shots] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const page = await (await browser.newContext({ viewport: { width: 1280, height: 800 } })).newPage();
  const errors = [];
  page.on("pageerror", (error) => errors.push(String(error)));
  const log = (count) => page.request.post(`${url}/log?count=${count}`);
  const rows = page.locator(".log-box tbody tr");
  const jump = page.locator(".log-jump");
  const look = () => page.evaluate(() => {
    const box = document.querySelector(".log-box");
    return { rows: box.querySelectorAll("tbody tr").length, atEnd: box.scrollHeight - box.scrollTop - box.clientHeight < 24,
      last: box.querySelector("tbody tr:last-child .log-message").textContent, top: box.scrollTop };
  });
  const last = (text) => page.waitForFunction((t) => document.querySelector(".log-box tbody tr:last-child .log-message")?.textContent === t, text);
  const out = {};
  await log(250);
  await page.goto(`${url}/#/logs`);
  await last("entry 250");
  out.opened = await look();
  await log(3);
  await last("entry 253");
  out.followed = await look();
  if (shots) await page.screenshot({ path: `${shots}/logs.png` });

  // Scrolling up stops following: new records don't move what is read, older ones load
  await page.evaluate(() => { document.querySelector(".log-box").scrollTop = 400; });
  await jump.waitFor();
  const reading = await look();
  await log(2);
  await page.waitForFunction(() => /^2 new records/.test(document.querySelector(".log-jump").textContent));
  out.kept = (await look()).top === reading.top;
  if (shots) await page.screenshot({ path: `${shots}/logs-reading.png` });
  await page.evaluate(() => { document.querySelector(".log-box").scrollTop = 0; });
  await page.waitForFunction(() => document.querySelectorAll(".log-box tbody tr").length > 200);
  for (let i = 0; i < 3; i++) { await page.evaluate(() => { document.querySelector(".log-box").scrollTop = 0; }); await page.waitForTimeout(300); }
  out.first = await rows.first().locator(".log-message").textContent();
  out.all = (await look()).rows;
  await jump.click();
  out.jumped = { ...(await look()), hidden: await jump.isHidden() };

  // Opening a record stops following too; the traceback stays folded
  await page.getByLabel("Search the log").fill("claim");
  await page.waitForFunction(() => document.querySelectorAll(".log-box tbody tr").length === 1);
  await page.locator(".log-message").click();
  out.error = await page.locator(".log-error").textContent();
  out.folded = !(await page.locator(".log-details pre").isVisible());
  await page.getByText("Technical details").click();
  out.unfolded = await page.locator(".log-details pre").isVisible();
  if (shots) await page.screenshot({ path: `${shots}/logs-error.png` });
  out.stopped = await jump.isVisible();
  await page.getByLabel("Search the log").fill("nothing like it");
  await page.getByText("No records match these filters.").waitFor();
  await page.getByLabel("Search the log").fill("");
  await page.getByLabel("Lowest level shown").selectOption("WARNING");
  await page.waitForFunction(() => document.querySelectorAll(".log-box tbody tr").length === 1);

  // A message takes one line until it opens: then its data is a tree, nested values folded.
  // The run page's table shows the same
  await page.getByLabel("Lowest level shown").selectOption("");
  await page.request.post(`${url}/request`);
  await page.getByLabel("Search the log").fill("options");
  await page.waitForFunction(() => {
    const messages = [...document.querySelectorAll(".log-box .log-message")];
    return messages.length === 1 && messages[0].textContent.startsWith("Request options");
  });
  const opened = async (row) => {
    const message = row.locator(".log-message");
    const height = async () => (await message.boundingBox()).height;
    const line = await page.evaluate(() => parseFloat(getComputedStyle(document.querySelector(".log-message")).lineHeight));
    const closed = await height();
    await message.click();
    return { oneLine: closed < 1.5 * line, text: await message.textContent(),
      tree: await row.locator(".json-node > summary").evaluateAll((all) => all.filter((s) => s.checkVisibility()).map((s) => s.textContent)),
      wide: await page.evaluate(() => document.documentElement.scrollWidth) };
  };
  out.logged = await opened(rows.first());
  if (shots) await page.screenshot({ path: `${shots}/logs-json.png` });
  await page.evaluate(async () => {
    const { records } = await (await fetch("api/logs?q=options")).json();
    document.querySelector("main").replaceChildren(...logSection(records.map((r) => ({ ...r, run_id: "r1" }))));
  });
  out.ofRun = await opened(page.locator("main tbody tr"));

  const phone = await (await browser.newContext({ viewport: { width: 360, height: 740 } })).newPage();
  await phone.goto(`${url}/#/logs`);
  await phone.locator(".log-box tbody tr").first().waitFor();
  out.phoneWidth = await phone.evaluate(() => document.documentElement.scrollWidth);
  out.tabs = await phone.evaluate(() => [...document.querySelectorAll("header nav > a, header nav summary")].every((a) => a.scrollWidth <= a.clientWidth));
  if (shots) await phone.screenshot({ path: `${shots}/logs-phone.png` });
  out.errors = errors;
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@needs_browser
def test_the_log_page_follows_until_you_read(tmp_path: Path) -> None:
    # A process of its own: threads other tests leave behind would write to its log
    server = subprocess.Popen(
        [sys.executable, "-c", _LOG_SERVER, f"sqlite:///{tmp_path / 'status.sqlite'}"],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert server.stdout is not None
        url = f"http://127.0.0.1:{int(server.stdout.readline())}"
        done = subprocess.run(
            ["node", "-e", _LOG_SCRIPT, url, os.environ.get("STUDIO_SHOTS", "")],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    finally:
        server.terminate()
        server.wait(10)
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout)
    assert result["opened"]["atEnd"] and result["opened"]["rows"] == 100
    assert result["followed"]["atEnd"] and result["followed"]["last"] == "entry 253"
    assert result["kept"]
    assert (result["first"], result["all"]) == ("could not claim a job", 256)
    assert result["jumped"]["atEnd"] and result["jumped"]["hidden"]
    assert result["jumped"]["last"] == "entry 255"
    assert result["error"] == "OSError: database is locked"
    assert result["folded"] and result["unfolded"] and result["stopped"]
    assert result["logged"] == result["ofRun"]
    assert result["logged"] == {
        "oneLine": True,
        "text": "Request options: ",
        "tree": ["{2 keys}", "messages: [1 item]"],
        "wide": 1280,
    }
    assert result["phoneWidth"] == 360 and result["tabs"]
    assert result["errors"] == []


_MODELS_SCRIPT = r"""
const { chromium } = require("playwright");
const [url, definition, shots] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const context = await browser.newContext({ viewport: { width: 1400, height: 900 } });
  await context.addInitScript((text) => localStorage.setItem("workflow-studio.draft",
    JSON.stringify({ text, name: "draft.json" })), definition);
  const page = await context.newPage();
  page.setDefaultTimeout(10000);
  let models = [{ model_id: "small", source: "both", capabilities: [], context_window: 8192, loaded: true },
    { model_id: "large", source: "registry", capabilities: ["function_calling"], context_window: null, loaded: null }];
  await page.route("**/api/models*", (route) => route.fulfill({ json: {
    models, default_model: "small", discovered_from: null, discovery_error: null } }));
  const out = {};
  const select = page.getByLabel("Listed models").first();
  const input = page.locator(".path-input > select + input").first();
  const state = async () => ({ select: await select.isVisible(), chosen: await select.inputValue(),
    input: await input.isVisible(), value: await input.inputValue() });
  await page.goto(`${url}/#/settings/project`);
  await select.waitFor();
  out.options = await select.locator("option").allTextContents();
  out.unlisted = await state();
  await select.selectOption("large");
  out.listed = await state();
  if (shots) await page.screenshot({ path: `${shots}/settings-model.png`, fullPage: true });
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await page.getByText("Saved to").waitFor();
  out.saved = (await (await page.request.get(`${url}/api/settings`)).json()).settings.model;
  await select.selectOption({ label: "Other (type its ID)…" });
  out.other = await state();
  models = [];
  await page.reload();
  await page.getByText("0 listed").waitFor();
  out.none = await state();
  models = [{ model_id: "small", source: "both", capabilities: [], context_window: null, loaded: null }];
  await page.goto(`${url}/#/create`);
  await page.reload();
  await page.locator(".diagram .nodes .node", { hasText: "extract_insights" }).click();
  await page.locator('select[aria-label="Listed models"]:visible').selectOption("small");
  if (shots) await page.screenshot({ path: `${shots}/editor-model.png` });
  out.draft = await page.evaluate(() => JSON.parse(localStorage.getItem("workflow-studio.draft")).text);
  await page.locator('select[aria-label="Listed models"]:visible').selectOption({ label: "Other (type its ID)…" });
  if (shots) await page.screenshot({ path: `${shots}/editor-other.png` });
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@needs_browser
def test_models_are_chosen_from_a_dropdown(tmp_path: Path) -> None:
    """In Settings and the editor; an ID that isn't listed is typed."""
    settings = tmp_path / "studio.json"
    settings.write_text(json.dumps({"base_url": "http://127.0.0.1:9/v1", "model": "mine"}))
    app = create_app(tmp_path / "status.json", settings_path=settings)
    definition = json.loads((EXAMPLES_DIR / "simple_sequential_workflow.json").read_text("utf-8"))
    with _serving(app) as url:
        done = subprocess.run(
            ["node", "-e", _MODELS_SCRIPT, url, json.dumps(definition)]
            + [os.environ.get("STUDIO_SHOTS", "")],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["options"] == [
        "None",
        "small · registry + server · loaded · 8k context",
        "large · registry · tools",
        "Other (type its ID)…",
    ]
    assert out["unlisted"] == {
        "select": True,
        "chosen": "\0other",
        "input": True,
        "value": "mine",
    }
    assert out["listed"] == {"select": True, "chosen": "large", "input": False, "value": "large"}
    assert out["saved"] == "large"
    assert out["other"]["input"] and out["other"]["value"] == "large"
    assert not out["none"]["select"] and out["none"]["input"]
    assert '"selected_model": "small"' in out["draft"]


_MCP_SCRIPT = r"""
const { chromium } = require("playwright");
const [url, shots] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const page = await (await browser.newContext({ viewport: { width: 1400, height: 900 } })).newPage();
  page.setDefaultTimeout(20000);
  const out = { errors: [] };
  page.on("pageerror", (error) => out.errors.push(error.message));
  const box = (name) => page.locator(`.mcp-servers input[data-name="${name}"]`);
  const saved = async () => (await (await page.request.get(`${url}/api/settings`)).json()).settings.mcp_disabled;
  const save = async () => {
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await page.getByText("Saved to").waitFor();
    await page.getByText("Saved to").waitFor({ state: "detached" }); // the page is drawn anew
    await box("basic-tools").waitFor();
  };
  await page.goto(`${url}/#/settings/project`);
  await box("basic-tools").waitFor();
  out.servers = await page.locator(".mcp-server > label code").allTextContents();
  out.broken = await page.locator(".mcp-server", { hasText: "broken" }).locator(".error").textContent();
  out.limits = (await page.locator(".mcp-server > label").allTextContents()).map((t) => t.match(/may take (\S+) s/)[1]);
  const tools = page.locator(".mcp-server", { hasText: "basic-tools" });
  await tools.locator("summary").click();
  await box("basic-tools/convert_units").uncheck();
  out.summary = await tools.locator("summary").textContent();
  if (shots) await tools.scrollIntoViewIfNeeded().then(() => page.screenshot({ path: `${shots}/settings-mcp.png` }));
  await box("broken").uncheck();
  await save();
  out.saved = await saved();
  out.kept = [await box("basic-tools").isChecked(), await box("basic-tools/convert_units").isChecked(), await box("broken").isChecked()];
  out.off = await page.locator(".mcp-server", { hasText: "broken" }).textContent();
  await box("broken").check();
  await tools.locator("summary").click();
  await box("basic-tools/convert_units").check();
  await save();
  out.restored = await saved();
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@needs_browser
def test_mcp_servers_and_tools_are_switched_in_the_settings(tmp_path: Path) -> None:
    config = tmp_path / "mcp.json"
    config.write_text(
        json.dumps({"mcpServers": {"broken": {"command": "/no/such/tool", "timeout_seconds": 7}}})
    )
    settings = tmp_path / "studio.json"
    settings.write_text(json.dumps({"mcp": "mcp.json", "mcp_disabled": ["gone"]}))
    app = create_app(tmp_path / "status.json", settings_path=settings)
    with _serving(app) as url:
        done = subprocess.run(
            ["node", "-e", _MCP_SCRIPT, url, os.environ.get("STUDIO_SHOTS", "")],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["servers"] == [OWN_MCP_SERVER, "basic-tools", "broken"]
    assert "Cannot connect to MCP server 'broken'" in out["broken"]
    assert out["limits"] == ["60", "60", "7"]
    assert out["summary"] == "7 of 8 tools on"
    assert out["saved"] == ["gone", "basic-tools/convert_units", "broken"]
    assert out["kept"] == [True, False, False]
    assert "Switch it on and save" in out["off"]
    assert out["restored"] == ["gone"]
    assert out["errors"] == []


_TOOL_CARD_SCRIPT = r"""
const { chromium } = require("playwright");
const [url, shots] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const page = await (await browser.newContext({ viewport: { width: 1200, height: 800 } })).newPage();
  page.setDefaultTimeout(20000);
  const out = { errors: [] };
  page.on("pageerror", (error) => out.errors.push(error.message));
  await page.goto(`${url}/#/analytics/flow`);
  const card = page.locator(".recommendation.tool");
  const change = card.getByRole("button", { name: "Change the step" });
  await change.click();
  out.unchosen = await card.locator(".error").textContent();
  out.text = await card.textContent();
  if (shots) await card.screenshot({ path: `${shots}/tool-card.png` });
  await card.getByLabel("Change it to").selectOption({ label: "Go on without the result" });
  await change.click();
  await page.waitForURL(/#\/create/);
  out.definition = JSON.parse(await (await page.waitForFunction(() =>
    [...document.querySelectorAll("textarea")].map((t) => t.value).find((v) => v.includes("tool_config")))).jsonValue());
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@needs_browser
def test_a_person_chooses_what_an_unreliable_tool_does(tmp_path: Path) -> None:
    pytest.importorskip("mcp")
    from tyrocraft.core import TinyDBEngine
    from tyrocraft.tests.test_tool_failures import TIMEOUT, Tools, _definition

    flows = tmp_path / "flows"
    flows.mkdir()
    (flows / "flow.json").write_text(json.dumps(_definition()))
    tools = Tools(TinyDBEngine(str(tmp_path / "status.json")))
    tools.add(12, TIMEOUT)
    app = create_app(tmp_path / "status.json", workflows_dir=flows)
    with _serving(app) as url:
        done = subprocess.run(
            ["node", "-e", _TOOL_CARD_SCRIPT, url, os.environ.get("STUDIO_SHOTS", "")],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["unchosen"] == "Choose what the step does instead."
    assert "Unreliable tool" in out["text"] and "set timeout_seconds of the server" in out["text"]
    assert out["definition"]["nodes"][0]["error_handling"] == {"strategy": "skip"}
    assert out["errors"] == []


_APPROVES_SCRIPT = r"""
const { chromium } = require("playwright");
const [url, shots] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const page = await (await browser.newContext({ viewport: { width: 1400, height: 900 }, deviceScaleFactor: 2 })).newPage();
  page.setDefaultTimeout(20000);
  const out = { errors: [], calls: [] };
  page.on("pageerror", (error) => out.errors.push(error.message));
  const shot = (name) => shots && page.screenshot({ path: `${shots}/${name}.png` });
  const start = async () => (await (await page.request.post(`${url}/api/runs`,
    { data: { file: "expenses.json", input: { total: "492.46" } } })).json()).run_id;
  const question = async (run) => {
    for (;;) {
      const { escalations } = await (await page.request.get(`${url}/api/runs/${run}`)).json();
      const open = escalations.find((e) => e.status === "open");
      if (open) return open;
      await page.waitForTimeout(50);
    }
  };
  const calls = async (run) => {
    await page.goto(`${url}/#/runs/${run}?tab=tools`);
    const row = page.locator("tr", { hasText: "ledger.write_note" });
    await row.waitFor();
    out.calls.push(await row.locator("td").nth(3).textContent());
  };
  const first = await start();
  const asked = await question(first);
  await page.goto(`${url}/#/escalations/${asked.escalation_id}`);
  out.shown = await page.locator(".approved-calls").textContent();
  await shot("approves-inbox");
  await page.request.post(`${url}/api/escalations/${asked.escalation_id}/resolve`, { data: { responder: "alex", action: "approve" } });
  await calls(first);
  await shot("approves-run");
  await page.goto(`${url}/#/settings/project`);
  const server = page.locator(".mcp-server", { hasText: "ledger" });
  await server.locator("summary").click();
  out.switches = await page.locator("input[data-unattended]").evaluateAll((all) => all.map((i) => i.dataset.unattended));
  const box = server.locator('input[data-unattended="ledger/write_note"]');
  out.off = await box.isChecked();
  await box.check();
  if (shots) await box.scrollIntoViewIfNeeded();
  await shot("approves-settings");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await page.getByText("Saved to").waitFor();
  out.saved = (await (await page.request.get(`${url}/api/settings`)).json()).settings.unattended_tools;
  const second = await start();
  await page.request.post(`${url}/api/escalations/${(await question(second)).escalation_id}/resolve`, { data: { responder: "alex", action: "later" } });
  await calls(second);
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@needs_browser
def test_approved_calls_and_unattended_tools_in_the_studio(tmp_path: Path) -> None:
    pytest.importorskip("mcp")
    server = {
        "command": "${TYROCRAFT_PYTHON}",
        "args": ["-m", "tyrocraft.tests.mcp_test_server"],
        "side_effects": ["write_note"],
    }
    (tmp_path / "mcp.json").write_text(json.dumps({"mcpServers": {"ledger": server}}))
    settings = tmp_path / "studio.json"
    settings.write_text(json.dumps({"mcp": "mcp.json", "workflows": "."}))
    schema = {"schema": {"source_type": "inline", "inline": {"type": "object"}}}
    total = {"from": "workflow_input.total"}
    actions = [
        {"id": "approve", "label": "Approve", "outcome": "continue", "approves": ["book"]},
        {"id": "later", "label": "Later", "outcome": "continue"},
        {"id": "reject", "label": "Reject", "outcome": "fail"},
    ]
    workflow = {
        "workflow_id": "expenses",
        "workflow_name": "Expenses",
        "version": "1.0.0",
        "execution_strategy": "dag",
        "workflow_input": schema,
        "workflow_output": schema,
        "nodes": [
            {
                "node_id": "approve",
                "node_type": "human",
                "dependencies": [],
                "input_mapping": {"total": total},
                "human_config": {"title": "Approve expenses", "actions": actions},
            },
            {
                "node_id": "book",
                "node_type": "tool",
                "dependencies": ["approve"],
                "input_mapping": {"text": total},
                "tool_config": {"server": "ledger", "tool": "write_note"},
            },
        ],
    }
    (tmp_path / "expenses.json").write_text(json.dumps(workflow))
    app = create_app(tmp_path / "status.json", settings_path=settings)
    with TestClient(app), _serving(app) as url:
        done = subprocess.run(
            ["node", "-e", _APPROVES_SCRIPT, url, os.environ.get("STUDIO_SHOTS", "")],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["shown"] == 'Approve also approves: ledger.write_note(text="492.46")'
    assert out["calls"] == ["alex", "not asked (setting)"]
    assert out["switches"] == ["ledger/write_note"]  # only tools with side effects have one
    assert out["off"] is False and out["saved"] == ["ledger/write_note"]
    assert out["errors"] == []


_BUILDER_WORKFLOWS_SCRIPT = r"""
const { chromium } = require("playwright");
const [url, shots] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const page = await (await browser.newContext({ viewport: { width: 1400, height: 900 } })).newPage();
  page.setDefaultTimeout(20000);
  const out = { errors: [] };
  page.on("pageerror", (error) => out.errors.push(error.message));
  await page.goto(`${url}/#/settings/project`);
  const box = (file) => page.locator(`input[data-workflow="${file}"]`);
  await box("fine.json").waitFor();
  const state = async (file) => [await box(file).isChecked(), await box(file).isEnabled()];
  out.before = { fine: await state("fine.json"), vague: await state("vague.json"), gone: await state("gone.json") };
  out.why = await page.locator(".workflow-switch", { hasText: "vague.json" }).locator("p").textContent();
  await box("fine.json").check();
  await box("gone.json").uncheck();
  if (shots) await page.locator(".workflow-switches").screenshot({ path: `${shots}/builder-workflows.png` });
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await page.getByText("Saved to").waitFor();
  out.saved = (await (await page.request.get(`${url}/api/settings`)).json()).settings.builder_workflows;
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@needs_browser
def test_workflows_are_offered_to_the_builder_in_the_settings(tmp_path: Path) -> None:
    pytest.importorskip("mcp")
    from tyrocraft.tests.test_builder_workflows import child

    vague = child("vague")
    vague["workflow_output"]["schema"]["inline"] = {"type": "object"}
    (tmp_path / "workflows").mkdir()
    for definition in (child("fine"), vague):
        file = tmp_path / "workflows" / f"{definition['workflow_id']}.json"
        file.write_text(json.dumps(definition))
    settings = tmp_path / "studio.json"
    settings.write_text(json.dumps({"workflows": "workflows", "builder_workflows": ["gone.json"]}))
    app = create_app(tmp_path / "status.json", settings_path=settings)
    with TestClient(app), _serving(app) as url:
        done = subprocess.run(
            ["node", "-e", _BUILDER_WORKFLOWS_SCRIPT, url, os.environ.get("STUDIO_SHOTS", "")],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    # One that can't be offered can't be switched on, but one that is on can be switched off
    assert out["before"] == {"fine": [False, True], "vague": [False, False], "gone": [True, True]}
    assert "declares no fields" in out["why"]
    assert out["saved"] == ["fine.json"]
    assert out["errors"] == []


_EXTRA_CHECKS_SCRIPT = r"""
const { chromium } = require("playwright");
const [url, shots] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const page = await (await browser.newContext({ viewport: { width: 1400, height: 900 } })).newPage();
  page.setDefaultTimeout(20000);
  const out = { errors: [], says: [] };
  page.on("pageerror", (error) => out.errors.push(error.message));
  await page.goto(`${url}/#/settings/project`);
  const share = page.getByRole("spinbutton", { name: /Extra checks \(% of/ }), most = page.getByLabel(/Extra checks a week/);
  const estimate = page.locator(".setting-estimate");
  await estimate.locator("p").waitFor();
  const says = async () => out.says.push(await estimate.locator("p").textContent());
  await says();
  const on = page.getByRole("switch", { name: /Extra checks \(% of/ });
  const save = page.getByRole("button", { name: "Save", exact: true });
  const state = async () => [await on.isChecked(), await share.isEnabled(), await share.inputValue()];
  out.states = [await state()];
  await on.check();
  await says();
  out.refused = [];
  for (const wrong of ["", "0", "101"]) {
    await share.fill(wrong);
    await save.click();
    out.refused.push(await page.locator(".setting-error:not(:empty)").allTextContents());
  }
  await share.fill("5");
  await says();
  await share.fill("50");
  await says();
  await most.fill("100");
  await says();
  await estimate.locator("summary").click();
  out.steps = await estimate.locator("li").allTextContents();
  if (shots) { await estimate.scrollIntoViewIfNeeded(); await page.screenshot({ path: `${shots}/extra-checks.png` }); }
  await share.fill("-5");
  await says();
  await share.fill("50");
  await most.fill("");
  const settings = async () => {
    const { settings: now } = await (await page.request.get(`${url}/api/settings`)).json();
    return [now.recommendation_extra_check_share, now.recommendation_extra_checks_per_week, now.switched_off];
  };
  await save.click();
  await page.getByText("Saved to").waitFor();
  out.saved = [await settings()];
  // Off: the field still shows the value, also after a reload, and on takes it again
  await page.reload();
  await share.fill("101");  // no value: the saved one is the last
  await on.uncheck();
  await says();
  await save.click();
  await page.getByText("Saved to").waitFor();
  out.saved.push(await settings());
  await page.reload();
  await on.waitFor();
  out.states.push(await state());
  if (shots) { await share.scrollIntoViewIfNeeded(); await page.screenshot({ path: `${shots}/switched-off.png` }); }
  await on.check();
  out.states.push(await state());
  // The memory of a workflow
  page.on("dialog", (dialog) => dialog.accept());
  await page.goto(`${url}/#/create?start`);
  await page.getByText("Blank canvas").click();
  await page.locator(".memory-card summary").click();
  const retire = page.getByRole("spinbutton", { name: /retire_after/ });
  const retires = page.getByRole("switch", { name: /retire_after/ });
  const memory = async () => out.memory.push([await retires.isChecked(), await retire.isEnabled(), await retire.inputValue()]);
  out.memory = [];
  await memory();
  await retire.fill("9");
  await retire.blur();
  await retires.uncheck();
  await memory();
  if (shots) { await retire.scrollIntoViewIfNeeded(); await page.screenshot({ path: `${shots}/memory.png` }); }
  await page.getByLabel(/Memory on/).uncheck();
  out.locked = await retires.isDisabled();
  await page.getByLabel(/Memory on/).check();
  await memory();
  await retires.check();
  await memory();
  await retire.fill("0");
  await retire.blur();
  await memory();
  // Empty: the engine chooses the share of the control group
  const control = page.getByRole("spinbutton", { name: /control_share/ });
  const controls = page.getByRole("switch", { name: /control_share/ });
  out.control = [];
  const shown = async () => out.control.push([await controls.isChecked(), await control.isEnabled(), await control.inputValue()]);
  await shown();
  for (const value of ["20", ""]) {
    await control.fill(value);
    await control.blur();
    await shown();
  }
  await controls.uncheck();
  await shown();
  await controls.check();
  await shown();
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@needs_browser
def test_the_settings_say_how_many_more_questions_to_expect(tmp_path: Path) -> None:
    from tyrocraft.core import EscalationStore, WorkflowEngine
    from tyrocraft.core.nosql_engine import TinyDBEngine
    from tyrocraft.tests.test_decision_limits import _workflow

    (tmp_path / "workflows").mkdir()
    (tmp_path / "workflows" / "expenses.json").write_text(json.dumps(_workflow()))
    settings = tmp_path / "studio.json"
    settings.write_text(json.dumps({"workflows": "workflows"}))
    store = tmp_path / "status.json"
    status = WorkflowStatusLogger(store=TinyDBEngine(str(store)))
    engine = WorkflowEngine(status_logger=status, escalations=EscalationStore(status.store))
    for _ in range(40):
        engine.execute(_workflow(), {"amount": 10})
    app = create_app(store, settings_path=settings)
    with TestClient(app), _serving(app) as url:
        done = subprocess.run(
            ["node", "-e", _EXTRA_CHECKS_SCRIPT, url, os.environ.get("STUDIO_SHOTS", "")],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["says"] == [
        "Off. In the last 7 days, there were about 40 cases a week to pick from.",
        "",  # on, without a number yet
        "At 5%: about 2 more questions a week, going by the last 7 days.",
        "At 50%: about 20 more questions a week, but at most 10, going by the last 7 days.",
        "At 50%: about 20 more questions a week, going by the last 7 days.",
        "",
        "Off. In the last 7 days, there were about 40 cases a week to pick from.",
    ]
    assert out["refused"] == [["Enter a whole number from 1 to 100, or switch it off."]] * 3
    assert out["states"] == [[False, False, ""], [False, False, "50"], [True, True, "50"]]
    assert out["steps"] == ["Expenses: check, about 40 cases a week"]
    last = {"recommendation_extra_check_share": 50}
    assert out["saved"] == [[50, None, {}], [None, None, last]]
    assert out["memory"] == [
        *([True, True, "30"], [False, False, "9"], [False, False, "9"]),
        *([True, True, "9"], [True, True, "9"]),  # 0 isn't taken
    ]
    assert out["control"] == [
        *([True, True, ""], [True, True, "20"], [True, True, ""]),
        *([False, False, ""], [True, True, ""]),
    ]
    assert out["locked"]
    assert out["errors"] == []


_IMPORT_JSON_SCRIPT = r"""
const { chromium } = require("playwright");
const [url, shots] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const page = await (await browser.newContext({ viewport: { width: 1400, height: 900 } })).newPage();
  page.setDefaultTimeout(20000);
  const out = { errors: [] };
  page.on("pageerror", (error) => out.errors.push(error.message));
  await page.goto(`${url}/#/create?start`);
  await page.locator(".start-card", { hasText: "Import JSON" }).click();
  await page.locator(".draft").waitFor();
  out.hash = new URL(page.url()).hash;
  out.title = await page.locator(".page-title h1").textContent();
  out.cards = await page.locator(".start-card").count();
  if (shots) await page.screenshot({ path: `${shots}/import-json.png`, fullPage: true });
  await page.locator(".draft").fill("{");
  const open = page.getByRole("button", { name: "Open in the editor" });
  await open.click();
  out.refused = await page.locator(".start-more .error").textContent();
  await page.locator(".draft").fill('{"workflow_id": "mine", "workflow_name": "Mine", "nodes": []}');
  out.cleared = await page.locator(".start-more .error").count();
  await open.click();
  await page.locator(".editor-bar").waitFor();
  out.editor = new URL(page.url()).hash;
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@needs_browser
def test_import_json_has_a_page_of_its_own(tmp_path: Path) -> None:
    app = create_app(tmp_path / "status.json")
    with TestClient(app), _serving(app) as url:
        done = subprocess.run(
            ["node", "-e", _IMPORT_JSON_SCRIPT, url, os.environ.get("STUDIO_SHOTS", "")],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert (out["hash"], out["title"], out["cards"]) == ("#/create/json", "Import JSON", 0)
    assert out["refused"].startswith("That is not JSON: ") and out["cleared"] == 0
    assert out["editor"] == "#/create"
    assert out["errors"] == []


_BPMN_CALLS_SCRIPT = r"""
const { chromium } = require("playwright");
const [url, xml, shots] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const page = await (await browser.newContext({ viewport: { width: 1400, height: 900 } })).newPage();
  page.setDefaultTimeout(20000);
  const out = { errors: [], sent: null };
  page.on("pageerror", (error) => out.errors.push(error.message));
  await page.route("**/api/bpmn/builds", (route) => {
    out.sent = route.request().postDataJSON();
    return route.fulfill({ status: 422, json: { error: "stop here", errors: [] } });
  });
  await page.goto(`${url}/#/create/bpmn`);
  await page.locator(".draft").fill(xml);
  const reads = () => page.waitForResponse((r) => r.url().endsWith("/api/bpmn"));
  const upload = { name: "p.bpmn", mimeType: "application/xml", buffer: Buffer.from(xml) };
  const chooser = page.waitForEvent("filechooser");
  await page.getByRole("button", { name: "Upload" }).click();
  await Promise.all([reads(), (await chooser).setFiles(upload)]);
  const select = (id) => page.locator(`select[data-call="${id}"]`);
  await select("c0").waitFor();
  out.before = [await select("c0").inputValue(), await select("c1").inputValue()];
  out.options = await select("c1").locator("option").allTextContents();
  out.calls = await page.locator(".bpmn-calls").textContent();
  if (shots) await page.screenshot({ path: `${shots}/bpmn-calls.png`, fullPage: true });
  await Promise.all([reads(), select("c1").selectOption("fine.json")]);
  await page.getByRole("button", { name: "Clarify and build", exact: true }).waitFor();
  out.after = [await select("c0").inputValue(), await select("c1").inputValue()];
  // Every control and cell starts and ends on the page's columns (or a half of one)
  out.offGrid = [];
  const offGrid = (width) => page.evaluate((width) => {
    const main = document.querySelector("main");
    const style = getComputedStyle(main);
    const left = main.getBoundingClientRect().x + parseFloat(style.paddingLeft);
    const inner = main.getBoundingClientRect().right - parseFloat(style.paddingRight) - left;
    const columns = width > 1240 ? 4 : width > 760 ? 2 : 1;
    const pitch = (inner + 16) / columns;
    const near = (x, lines) => lines.some((line) => Math.abs(line - x) < 1.6);
    const starts = [0, 1, 2, 3].slice(0, columns).map((n) => left + n * pitch);
    const halves = starts.map((x) => x + (pitch - 16) / 2);
    const found = [];
    for (const e of document.querySelectorAll(".start-more :is(button, select, textarea), .rows.on-columns > li > *, ul.rows")) {
      const { x, right, width: own } = e.getBoundingClientRect();
      if (!own) continue;
      const joined = e.closest(".json-actions") ? halves : [];
      if (!near(x, [...starts, ...joined]) || !near(right, [...starts.map((s) => s + pitch - 16), ...joined])) {
        found.push([width, e.textContent.slice(0, 30), x, right]);
      }
      if (e.scrollWidth > e.clientWidth + 1 && e.matches("button")) found.push([width, "cut off", e.textContent]);
    }
    if (document.documentElement.scrollWidth > innerWidth) found.push([width, "page too wide"]);
    return found;
  }, width);
  for (const width of [390, 800, 1241, 1400, 1920]) {
    await page.setViewportSize({ width, height: 900 });
    out.offGrid.push(...await offGrid(width));
    if (shots) await page.screenshot({ path: `${shots}/bpmn-${width}.png`, fullPage: true });
  }
  await page.setViewportSize({ width: 1400, height: 900 });
  await page.getByRole("button", { name: "Build without questions" }).click();
  await page.getByText("stop here").waitFor();
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@needs_browser
def test_a_workflow_is_chosen_for_a_call_in_the_bpmn_import(tmp_path: Path) -> None:
    pytest.importorskip("mcp")
    from tyrocraft.tests.test_builder_workflows import _calls, child

    (tmp_path / "workflows").mkdir()
    (tmp_path / "workflows" / "fine.json").write_text(json.dumps(child("fine")))
    settings = tmp_path / "studio.json"
    settings.write_text(json.dumps({"workflows": "workflows", "builder_workflows": ["fine.json"]}))
    app = create_app(tmp_path / "status.json", settings_path=settings)
    with TestClient(app), _serving(app) as url:
        shots = os.environ.get("STUDIO_SHOTS", "")
        done = subprocess.run(
            ["node", "-e", _BPMN_CALLS_SCRIPT, url, _calls("fine", "Process_0x1"), shots],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["before"] == ["fine.json", ""]
    assert out["options"] == ["Leave out", "Fine (fine.json)"]
    assert "No workflow has the ID 'Process_0x1'." in out["calls"]
    assert out["after"] == ["fine.json", "fine.json"]
    assert out["offGrid"] == []
    assert out["sent"]["calls"] == {"c1": "fine.json"} and out["sent"]["leave_out"] is False
    assert out["errors"] == []


_FINISHED_SCRIPT = r"""
const { chromium } = require("playwright");
const { execFileSync } = require("child_process");
const [url, python, store, shots] = process.argv.slice(1);
const finish = (runId, outcome) => execFileSync(python, ["-c", `
import sys
from tyrocraft.core.nosql_engine import open_store
from tyrocraft.core.status_logger import WorkflowStatusLogger
status = WorkflowStatusLogger(open_store(sys.argv[1]))
status.workflow_started(sys.argv[2], {"workflow_id": "nightly", "workflow_name": "Nightly " + sys.argv[2]})
ok = sys.argv[3] == "ok"
status.workflow_finished(sys.argv[2], ok, error=None if ok else "Node 'a' failed: no answer")
`, store, runId, outcome]);
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1400, height: 900 } });
  const out = { errors: [] };
  page.on("pageerror", (error) => out.errors.push(String(error)));
  const rows = page.locator("table.runs tbody tr");
  const count = page.locator("#inbox-count");
  const box = (name) => page.getByRole("checkbox", { name });
  await page.goto(`${url}/#/settings`);
  out.defaults = [await box("List failed runs in the Inbox").isChecked(), await box("List successful runs in the Inbox").isChecked()];
  await page.goto(`${url}/#/inbox?filter=open`);
  await page.locator("p.empty").waitFor();
  out.before = await rows.count(); // the run that failed before the first visit
  finish("ok1", "ok");
  finish("bad1", "failed");
  await rows.filter({ hasText: "Nightly bad1" }).waitFor(); // by itself
  out.failed = await rows.locator("td:first-child").allTextContents();
  await page.goto(`${url}/#/settings`);
  await box("List successful runs in the Inbox").check();
  finish("ok2", "ok");
  await page.goto(`${url}/#/inbox?filter=open`);
  await rows.filter({ hasText: "Nightly ok2" }).waitFor();
  await page.waitForFunction(() => document.getElementById("inbox-count").textContent === "2");
  out.both = await rows.count();
  if (shots) await page.screenshot({ path: `${shots}/finished.png` });
  await rows.first().click();
  await page.waitForFunction(() => location.hash.startsWith("#/runs/ok2"));
  await page.goto(`${url}/#/inbox?filter=open`);
  await page.getByRole("button", { name: "Mark all as read" }).click();
  await page.waitForFunction(() => document.getElementById("inbox-count").textContent === "");
  await page.waitForFunction(() => !document.querySelector("table.runs")); // drawn again
  out.read = await rows.count();
  await page.reload();
  await page.locator("p.empty").waitFor();
  out.reloaded = await rows.count();
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@needs_browser
def test_the_inbox_lists_finished_runs_until_they_are_read(tmp_path: Path) -> None:
    store = f"sqlite:///{tmp_path / 'status.sqlite'}"
    with open_store(store) as opened:
        status = WorkflowStatusLogger(opened)
        status.workflow_started("old", {"workflow_id": "nightly"})
        status.workflow_finished("old", False, error="earlier")
    with _serving(create_app(store, EXAMPLES_DIR)) as url:
        done = subprocess.run(
            ["node", "-e", _FINISHED_SCRIPT, url, sys.executable, store]
            + [os.environ.get("STUDIO_SHOTS", "")],
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["errors"] == []
    assert out["defaults"] == [True, False]
    assert out["before"] == 0
    assert len(out["failed"]) == 1 and "no answer" in out["failed"][0]
    assert out["both"] == 2
    assert out["read"] == out["reloaded"] == 0


_LESSONS_SCRIPT = r"""
const { chromium } = require("playwright");
const [url, shots] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1400, height: 900 } });
  await page.addInitScript(() => localStorage.setItem("workflow-studio.responder", "kim"));
  const out = { errors: [] };
  page.on("pageerror", (error) => out.errors.push(String(error)));
  page.on("dialog", (dialog) => dialog.accept());
  const shot = async (name) => { if (shots) await page.screenshot({ path: `${shots}/${name}.png`, fullPage: true }); };
  const cards = page.locator(".lesson");
  // The Inbox: approve one lesson in other words, reject the other
  await page.goto(`${url}/#/inbox`);
  await cards.first().waitFor();
  // Loaded on its own, maybe after the cards
  await page.locator("#inbox-count:not(:empty)").waitFor();
  out.count = await page.locator("#inbox-count").textContent();
  out.proposed = await page.locator(".lesson textarea").evaluateAll((all) => all.map((e) => e.value).sort());
  await shot("inbox");
  const about = (value) => cards.filter({ has: page.locator("textarea") }).nth(out.order.indexOf(value));
  out.order = await page.locator(".lesson textarea").evaluateAll((all) => all.map((e) => e.value));
  await about("Shout").getByRole("button", { name: "Reject" }).click();
  await page.waitForFunction(() => document.querySelectorAll(".lesson").length === 2);
  const briefly = cards.filter({ has: page.getByRole("button", { name: "Approve" }) });
  await briefly.locator("textarea").fill("Answer briefly.");
  await briefly.getByRole("button", { name: "Approve" }).click();
  await page.waitForFunction(() => document.querySelectorAll(".lesson").length === 1);
  await shot("lesson-change");
  out.rows = await page.locator(".lesson .recommendation-actions").evaluateAll((rows) => rows.map((row) =>
    [...row.querySelectorAll("button")].map((b) => { const { left, right } = b.getBoundingClientRect(); return [left, right]; })));
  out.duplicates = await cards.filter({ hasText: "Same mistake" }).locator("li").allTextContents();
  const same = cards.filter({ hasText: "Same mistake" });
  await same.getByRole("button", { name: "Accept" }).click();
  await page.waitForFunction(() => document.querySelectorAll(".lesson").length === 0);
  // The workflow's analytics page: reword, pin, delete, and the old format
  await page.goto(`${url}/#/analytics/flow`);
  await cards.first().waitFor();
  await shot("lessons");
  out.listed = await page.locator(".lesson p:not(.muted)").allTextContents();
  const learned = cards.filter({ hasText: "learned" });
  await learned.getByRole("button", { name: "Reword" }).click();
  await learned.locator("textarea").fill("Say yes or no.");
  await learned.getByRole("button", { name: "Save" }).click();
  const reworded = cards.filter({ hasText: "Say yes or no." });
  await reworded.getByRole("button", { name: "Pin" }).click();
  await reworded.getByRole("button", { name: "Unpin" }).waitFor();
  out.states = (await page.locator(".lesson .status").allTextContents()).sort();
  const brief = cards.filter({ hasText: "Answer briefly." });
  await brief.getByRole("button", { name: "Pin" }).click();
  await brief.getByText("pinned").waitFor();
  await brief.getByRole("button", { name: "Unpin" }).click();
  await brief.locator(".status", { hasText: "approved" }).waitFor();
  await cards.filter({ hasText: "Shout" }).getByRole("button", { name: "Delete" }).click();
  await page.waitForFunction(() => document.querySelectorAll(".lesson").length === 2);
  await page.getByRole("button", { name: "Delete them" }).click();
  await page.getByRole("button", { name: "Delete them" }).waitFor({ state: "detached" });
  await page.setViewportSize({ width: 390, height: 844 });
  out.overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  await shot("lessons-phone");
  // What was decided, and how often it was accepted
  out.rates = await page.locator(".decisions tbody tr").allTextContents();
  await page.locator(".decisions summary").click();
  out.decisions = await page.locator(".decisions li").allTextContents();
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@needs_browser
def test_lessons_are_approved_in_the_inbox_and_managed_on_the_analytics_page(
    tmp_path: Path,
) -> None:
    store_path = str(tmp_path / "status.sqlite")
    with open_store(store_path) as store:
        Recorder(store).run([_task()])
        memory = NodeMemory(store=store)
        memory.record("flow", "a", "f", ['`answer` must be one of: "yes", "no".'], run_id="r1")
        memory.propose("flow", "a", "Be brief", run_id="r1", proposed_by="ann")
        memory.propose("flow", "a", "Shout", run_id="r1", proposed_by="ann")
        store.insert(memory.collection, {"workflow_id": "flow", "lesson": "SECRET", "count": 1})
        memory.record("other", "b", "f", ["Use one sentence.", "One sentence only."], run_id="r2")
        kept, other = [m["lesson_id"] for m in memory.lessons("other")]
        memory.propose_change(kept, "merge", "Same mistake", proposed_by="mcp", duplicates=[other])
    app = create_app(store_path, tmp_path)
    with TestClient(app), _serving(app) as url:
        shots = os.environ.get("STUDIO_TEST_SHOTS", "")  # a directory, to look at the pages
        done = subprocess.run(
            ["node", "-e", _LESSONS_SCRIPT, url, shots],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["errors"] == []
    assert out["count"] == "3"
    assert len(out["duplicates"]) == 1
    change, own = out["rows"]
    assert (len(change), len(own)) == (2, 3)
    assert change == own[:2]  # the buttons of both rows are in the same columns
    assert out["proposed"] == ["Be brief", "Shout"]
    assert sorted(out["listed"]) == [
        "Answer briefly.",
        "Shout",
        '`answer` must be one of: "yes", "no".',
    ]
    assert out["states"] == ["approved", "pinned", "rejected"]
    assert out["rates"] == ["Proposed lessonpeople1 of 2 (50%)"]
    assert ["accepted “Be brief”" in d for d in out["decisions"]] == [True, False]
    assert out["overflow"] <= 0
    with open_store(store_path) as store:
        memory = NodeMemory(store=store)
        lessons = {m["text"]: (m["pinned"], m.get("reviewed_by")) for m in memory.lessons("flow")}
        assert lessons == {"Answer briefly.": (False, "kim"), "Say yes or no.": (True, None)}
        assert len(memory.lessons("other")) == 1  # merged
        assert memory.count_old() == 0


_FORM_SCRIPT = r"""
const { chromium } = require("playwright");
const [url, run, node, shots] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const context = await browser.newContext({ viewport: { width: 1400, height: 1000 }, permissions: ["clipboard-read", "clipboard-write"] });
  const page = await context.newPage();
  const out = { errors: [] };
  page.on("pageerror", (error) => out.errors.push(String(error)));
  const copied = () => page.evaluate(() => navigator.clipboard.readText());
  const copy = (text) => page.evaluate((t) => navigator.clipboard.writeText(t), text);
  const shot = (name) => shots && page.screenshot({ path: `${shots}/${name}.png` });

  // The input form: a field's Copy, Paste and Upload, then the whole form's Paste
  await page.goto(`${url}/#/workflows/form.json`);
  const panel = page.locator(".run-panel");
  const button = (name) => panel.getByRole("button", { name, exact: true });
  const text = panel.getByRole("textbox", { name: "Long text" });
  await text.fill("typed");
  await button("Copy Long text").click();
  await page.waitForFunction(async () => await navigator.clipboard.readText() === "typed");
  await copy("pasted\ntext");
  await button("Paste into Long text").click();
  await page.waitForFunction(() => document.querySelector(".run-input-form textarea").value === "pasted\ntext");
  out.focused = await text.evaluate((e) => e === document.activeElement);
  const open = async (file) => {
    const [chooser] = await Promise.all([page.waitForEvent("filechooser"), button("Upload a text file into Long text").click()]);
    await chooser.setFiles(file);
  };
  await open({ name: "a.pdf", mimeType: "application/pdf", buffer: Buffer.from([0x25, 0x00, 0xff]) });
  const note = panel.locator(".field-note:not(:empty)");
  await note.waitFor();
  out.binary = [await note.textContent(), await text.inputValue()];
  await open({ name: "a.txt", mimeType: "text/plain", buffer: Buffer.from("from a file") });
  await page.waitForFunction(() => document.querySelector(".run-input-form textarea").value === "from a file");
  const download = async (scope) => {
    const [file] = await Promise.all([page.waitForEvent("download"), scope.getByRole("button", { name: "Download Long text as a text file" }).click()]);
    return [file.suggestedFilename(), require("fs").readFileSync(await file.path(), "utf8")];
  };
  out.download = await download(panel);
  out.downloads = await panel.getByRole("button", { name: /^Download .* as a text file$/ }).count();
  await copy("many");
  await button("Paste into count").click();
  await note.waitFor();
  out.refused = await note.textContent();
  await copy("7");
  await button("Paste into count").click();
  await page.waitForFunction(() => document.querySelector(".run-input-form input[type=number]").value === "7");
  await copy("formal");
  await button("Paste into tone").click();
  await page.waitForFunction(() => document.querySelector(".run-input-form select").value === "formal");
  await copy('{"city": "Bonn"}');
  await button("Paste into place").click();
  await page.waitForFunction(() => [...document.querySelectorAll(".run-input-form fieldset fieldset input")].some((e) => e.value === "Bonn"));
  await panel.getByRole("textbox", { name: "Long text" }).click(); // its label, not a button, names it
  await shot("form-input");
  // The panel's buttons end or start on the middle of the side column, as the page's actions do
  out.formActions = await panel.locator(".json-actions").count();
  await panel.getByRole("radio", { name: "JSON" }).click(); // the actions for the whole input
  out.labels = await panel.locator(".json-actions button").allTextContents();
  out.offGrid = await page.evaluate(() => {
    const box = (e) => e.getBoundingClientRect();
    const column = box(document.querySelector(".run-panel"));
    const middle = column.x + column.width / 2;
    const pairs = [...document.querySelectorAll(".run-panel .json-actions .btn-group")].map((e) => box(e.lastElementChild).x);
    return [...pairs, box(document.querySelector(".run-panel .run-input-head .segmented")).x]
      .filter((x) => Math.abs(x - middle) > 1.6);
  });
  await button("Copy").click();
  await page.waitForFunction(async () => (await navigator.clipboard.readText()).startsWith("{"));
  out.whole = JSON.parse(await copied());
  await copy('{"text": "all of it"}');
  await button("Paste").click();
  await page.waitForFunction(() => document.querySelector(".run-input").value.includes("all of it"));
  await panel.getByRole("radio", { name: "Form" }).click();
  await page.waitForFunction(() => document.querySelector(".run-input-form textarea").value === "all of it");

  // A run's input and output as forms, or JSON
  await page.goto(`${url}/#/runs/${run}?tab=io`);
  const input = page.locator(".payload", { has: page.locator("h4", { hasText: "Workflow input" }) });
  await input.locator(".value-form").first().waitFor();
  out.shown = await input.locator(".value-form .field-head").allTextContents();
  out.values = await input.locator(".value").allTextContents();
  await input.getByRole("button", { name: "Copy Long text" }).click();
  await page.waitForFunction(async () => await navigator.clipboard.readText() === "Hello\\nworld");
  out.runDownload = await download(input);
  out.runDownloads = await input.getByRole("button", { name: /^Download .* as a text file$/ }).count();
  out.inputs = await input.locator("input, textarea").count();
  await shot("form-run");
  await input.getByRole("radio", { name: "JSON" }).click();
  await input.locator(".json-node").first().waitFor();
  out.asJson = await input.locator(".value-form").count();
  out.outputForms = await page.locator(".payload", { has: page.locator("h4", { hasText: "Workflow output" }) }).locator(".value-form").count();

  // A node's, in its panel
  await page.getByRole("tab", { name: "Graph" }).click();
  await page.locator(`svg.graph g.node[data-node-id="${node}"]`).first().click();
  await page.locator(".node-panel .value-form").first().waitFor();
  out.node = await page.locator(".node-panel .payload h4").allTextContents();
  await shot("form-node");
  await page.setViewportSize({ width: 390, height: 844 });
  out.phoneOverflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@needs_browser
def test_inputs_and_outputs_are_forms_whose_fields_copy_and_paste(tmp_path: Path) -> None:
    workflow = json.loads((EXAMPLES_DIR / "single_task_summary.json").read_text(encoding="utf-8"))
    workflow["workflow_id"] = "form"
    fields = {
        "text": {"type": "string", "title": "Long text", "description": "What to sum up"},
        "count": {"type": "integer"},
        "tone": {"enum": ["formal", "casual"]},
        "place": {"type": "object", "properties": {"city": {"type": "string", "maxLength": 80}}},
    }
    schema = {"type": "object", "properties": fields, "required": ["text"]}
    example = {"place": {"city": "Rome"}, "count": 2, "text": "Hello\nworld"}
    workflow["workflow_input"] = {
        "schema": {"source_type": "inline", "inline": schema},
        "examples": [example],
    }
    [node] = workflow["nodes"]
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "form.json").write_text(json.dumps(workflow), encoding="utf-8")
    app = create_app(tmp_path / "status.sqlite", workflows)
    with TestClient(app) as client, _serving(app) as url:
        started = _start(client, "form.json", input=example, dry_run=True)
        assert started.status_code == 202, started.text
        run_id = started.json()["run_id"]
        run = _finished(client, run_id, timeout=30)
        assert run["input_schema"]["properties"]["text"]["title"] == "Long text"
        shots = os.environ.get("STUDIO_SHOTS", "")
        done = subprocess.run(
            ["node", "-e", _FORM_SCRIPT, url, run_id, node["node_id"], shots],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["errors"] == []
    assert out["focused"]
    assert out["binary"] == ["a.pdf is not a text file (UTF-8)", "pasted\ntext"]
    assert out["download"] == ["Long_text.txt", "from a file"]
    assert out["downloads"] == 1  # city is short
    assert out["runDownload"] == ["Long_text.txt", "Hello\nworld"]
    assert out["runDownloads"] == 1
    assert out["refused"] == "Not a number"
    assert out["whole"] == {
        "text": "from a file",
        "count": 7,
        "tone": "formal",
        "place": {"city": "Bonn"},
    }
    assert out["formActions"] == 0  # each action once: at its field
    assert out["labels"] == ["Copy", "Paste", "Download", "Upload"]
    assert out["offGrid"] == []
    # In the schema's order, by its titles
    assert out["shown"] == ["Long textWhat to sum up", "count", "place", "city"]
    assert out["values"] == ["Hello\nworld", "2", "Rome"]
    assert out["inputs"] == 0  # read-only
    assert out["asJson"] == 0 and out["outputForms"] > 0
    assert [title.split()[0] for title in out["node"]] == ["Input", "Output"]
    assert out["phoneOverflow"] <= 0


_INPUTS_SCRIPT = r"""
const { chromium } = require("playwright");
const [url, definition, shots] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const context = await browser.newContext({ viewport: { width: 1400, height: 1000 } });
  await context.addInitScript((text) => localStorage.setItem("workflow-studio.draft",
    JSON.stringify({ text, name: "draft.json" })), definition);
  const page = await context.newPage();
  const failures = [];
  page.on("pageerror", (error) => failures.push(String(error)));
  await page.goto(`${url}/#/create`);
  const mapping = () => page.evaluate(() => JSON.parse(document.querySelector("textarea.draft[aria-label^='Workflow definition']").value).nodes[1].input_mapping);
  await page.locator('.diagram .node[data-id="total"]').click();
  const card = page.locator('.node-card[data-node="total"]');
  await card.getByText("Inputs (input_mapping)").scrollIntoViewIfNeeded();
  if (shots) await card.screenshot({ path: `${shots}/inputs.png` });
  const out = { type: await card.locator(".mapping-row").first().innerText() };
  await card.getByLabel("expressions: value").fill('["${load.output.sum} * 2"]');
  await card.getByLabel("expressions: value").press("Tab");
  const load = card.getByRole("button", { name: "Remove the dependency on load" });
  await load.click();
  await load.waitFor({ state: "detached" });
  await card.getByRole("button", { name: "Add an input" }).click();
  await card.getByLabel("input: path").fill("load.output.count");
  await card.getByLabel("input: path").press("Tab");
  out.connected = await load.count() === 1;
  await card.getByLabel("input: transform").fill("length");
  await card.getByLabel("input: transform").press("Tab");
  await card.getByLabel("input: copied or fixed").selectOption("value");
  await card.getByLabel("Input name").nth(1).fill("count");
  await card.getByLabel("Input name").nth(1).press("Tab");
  await card.getByLabel("count: value").waitFor();
  out.edited = await mapping();
  await card.getByRole("button", { name: "Remove input count" }).click();
  out.removed = await mapping();
  await page.locator('.diagram .node[data-id="load"]').click();
  const other = page.locator('.node-card[data-node="load"]');
  await other.locator('datalist[id^="inputs-"] option').first().waitFor({ state: "attached" });
  await other.getByRole("button", { name: "Add an input" }).click();
  out.offered = await other.getByLabel("Input name").nth(1).inputValue();
  await page.goto(`${url}/#/workflows/mapped.json?tab=plan`);
  await page.locator(".plan-node", { hasText: "total" }).first().click();
  out.shown = await page.locator(".plan-inputs").innerText();
  if (shots) await page.screenshot({ path: `${shots}/plan.png` });
  await browser.close();
  process.stdout.write(JSON.stringify({ ...out, failures }));
})().catch((error) => { console.error(error); process.exit(1); });
"""


@needs_browser
def test_inputs_are_edited_in_the_node_forms_and_shown_in_the_plan(tmp_path: Path) -> None:
    from tyrocraft.basic_tools_server import build_server
    from tyrocraft.tests.test_mappings import tool, workflow

    formula = {"value": ["(${load.output.sum}) * 1.19"]}
    definition = workflow(
        tool("load", "aggregate", {"numbers": {"from": "workflow_input.numbers"}}),
        tool("total", "calculate", {"expressions": formula}, "load"),
    )
    (tmp_path / "workflows").mkdir()
    (tmp_path / "workflows" / "mapped.json").write_text(json.dumps(definition))
    store = tmp_path / "status.json"
    store.write_text("{}")
    servers = {"basic-tools": {"server": build_server()}}
    with _serving(create_app(store, tmp_path / "workflows", mcp_servers=servers)) as url:
        shots = os.environ.get("STUDIO_SHOTS", "")
        done = subprocess.run(
            ["node", "-e", _INPUTS_SCRIPT, url, json.dumps(definition), shots],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["failures"] == [] and "list" in out["type"]
    expressions = {"value": ["${load.output.sum} * 2"]}
    count = {"value": "${load.output.count}", "transform": "length"}
    assert out["connected"] and out["offered"] == "percentiles"
    assert out["edited"] == {"expressions": expressions, "count": count}
    assert out["removed"] == {"expressions": expressions}
    assert out["shown"] == 'expressions ← ["(${load.output.sum}) * 1.19"]'


# ------------------------------------------------------------ errors of a form


@needs_node
def test_validation_errors_are_told_in_plain_words_at_their_field() -> None:
    """From the messages the validator really gives, which stay as they are."""
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["message"],
        "properties": {
            "message": {"type": "string", "minLength": 1},
            "note": {"type": "string", "minLength": 5, "maxLength": 8},
            "count": {"type": "integer", "minimum": 1, "maximum": 9},
            "tone": {"enum": ["warm", "formal"]},
            "code": {"pattern": "^A"},
            "items": {"type": "array", "items": {"type": "object", "required": ["order_id"]}},
        },
    }

    def told(value: Dict[str, Any]) -> Any:
        [error] = SchemaValidator.validate({"message": "x", **value}, schema)[1]
        [found] = _lib(("fieldError", [f"Input validation: {error}"]))
        assert found["original"].endswith(error)
        return found["field"], found["text"]

    [missing] = _lib(("fieldError", [SchemaValidator.validate({}, schema)[1][0]]))
    assert (missing["field"], missing["text"]) == ("message", "Enter a message.")
    assert told({"message": ""}) == ("message", "This can't be empty.")
    assert told({"note": "abc"}) == ("note", "This is too short.")
    assert told({"note": "abcdefghijk"}) == ("note", "This is too long.")
    assert told({"count": 0}) == ("count", "This has to be at least 1.")
    assert told({"count": 10}) == ("count", "This can be at most 9.")
    assert told({"count": "x"}) == ("count", "This has to be a whole number.")
    assert told({"tone": "rude"}) == ("tone", "Choose one of: warm, formal.")
    assert told({"items": [{}]}) == ("items.0.order_id", "Enter an order id.")
    field, text = told({"code": "B"})
    assert field == "code" and "does not match" in text  # without a translation: as it is
    assert _lib(("fieldError", ["No model configured"])) == [None]
