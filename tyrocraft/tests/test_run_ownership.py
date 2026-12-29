"""Who goes on with a run whose process has ended (#616, #574, #608, #620)."""

import argparse
import json
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List
from unittest.mock import AsyncMock

import pytest
from starlette.testclient import TestClient

from tyrocraft import cli
from tyrocraft.application import escalations as escalations_uc
from tyrocraft.application import runs as runs_uc
from tyrocraft.application.context import AppContext
from tyrocraft.application.errors import Conflict
from tyrocraft.core.mcp_tools import MCPToolManager
from tyrocraft.interfaces import commands
from tyrocraft.interfaces.client import LocalClient
from tyrocraft.runtime.worker import JOBS_COLLECTION, JobQueue
from tyrocraft.studio import create_app
from tyrocraft.tests.test_example_workflows import EXAMPLES_DIR
from tyrocraft.tests.test_mcp_tools import _workflow

FLOW = "expense_approval.json"
MAIN = "from tyrocraft.cli import main; main()"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "workflows").mkdir()
    shutil.copy(EXAMPLES_DIR / FLOW, tmp_path / "workflows" / FLOW)
    return tmp_path


@pytest.fixture
def contexts(project: Path) -> Iterator[Callable[[], AppContext]]:
    """Opens the project as another process would."""
    opened: List[AppContext] = []

    def open_context() -> AppContext:
        opened.append(
            AppContext.from_settings(project / "s.sqlite", workflows_dir=project / "workflows")
        )
        return opened[-1]

    yield open_context
    for ctx in opened:
        ctx.close()


def _input() -> Dict[str, Any]:
    """An expense over the limit, so that a person is asked."""
    definition = json.loads((EXAMPLES_DIR / FLOW).read_text())
    for example in definition["workflow_input"]["examples"]:
        return dict(example)
    raise AssertionError("no example")


def _wait_for(check: Callable[[], Any], timeout: float = 20) -> Any:
    deadline = time.monotonic() + timeout
    while not (found := check()):
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)
    return found


def _suspended(ctx: AppContext) -> str:
    run_id = str(runs_uc.start_run(ctx, FLOW, _input()))
    _wait_for(lambda: runs_uc.get_run(ctx, run_id).status == "suspended")
    return run_id


def _approve(ctx: AppContext, run_id: str) -> None:
    [asked] = escalations_uc.list_escalations(ctx, run_id=run_id, status=["open"]).escalations
    action = asked.actions[0].id
    escalations_uc.act_on_escalation(ctx, asked.escalation_id, "resolve", "ann", action, None, None)


def test_a_closed_process_hands_its_runs_over_at_once(contexts: Callable[[], AppContext]) -> None:
    """Also an MCP server's or a Studio's, whose own worker goes on after a restart."""
    first = contexts()
    run_id = _suspended(first)
    began = time.monotonic()
    first.close()
    assert time.monotonic() - began < 3

    second = contexts()
    run = runs_uc.get_run(second, run_id)
    assert run.status == "suspended" and run.error is None  # not recorded as cancelled
    [asked] = run.escalations
    second.worker()  # starts no run: what a session that ended left behind is enough
    _approve(second, run_id)
    _wait_for(lambda: runs_uc.get_run(second, run_id).status == "succeeded", 10)
    [answered] = runs_uc.get_run(second, run_id).escalations
    assert answered.escalation_id == asked.escalation_id


def test_a_command_leaves_the_runs_of_others_alone(contexts: Callable[[], AppContext]) -> None:
    first = contexts()
    left = _suspended(first)
    first.close()
    _approve(second := contexts(), left)

    second.own_runs = set()  # as every command has it
    mine = _suspended(second)
    assert runs_uc.get_run(second, left).status == "suspended"
    assert mine != left

    # ... unless it was told to go on with that one
    assert runs_uc.resume_run(second, left).run_id == left
    _wait_for(lambda: runs_uc.get_run(second, left).status == "succeeded", 10)


def test_a_run_is_not_executed_twice_or_before_the_answer(
    contexts: Callable[[], AppContext],
) -> None:
    first, second = contexts(), contexts()
    run_id = _suspended(first)
    [asked] = escalations_uc.list_escalations(first, run_id=run_id).escalations
    with pytest.raises(Conflict, match=f"waits for an answer to .*{asked.escalation_id}"):
        runs_uc.resume_run(second, run_id)
    jobs = second.run_store()
    jobs.refresh()
    held = jobs.find_one(JOBS_COLLECTION, {"run_id": run_id})
    assert held and held["status"] == "claimed" and held["attempts"] == 1


def test_a_run_nobody_executes_can_be_cancelled(contexts: Callable[[], AppContext]) -> None:
    first = contexts()
    run_id = _suspended(first)
    first.close()
    second = contexts()
    second.run_worker = False

    runs_uc.cancel_run(second, run_id, "kim")

    run = runs_uc.get_run(second, run_id)
    assert (run.status, run.error) == ("cancelled", "Cancelled by kim")
    assert not [n for n in run.nodes if n.status in ("running", "waiting")]


def _tyrocraft(project: Path, *args: str) -> "subprocess.CompletedProcess[str]":
    command = [sys.executable, "-c", MAIN, *args]
    return subprocess.run(
        command, cwd=project, capture_output=True, text=True, timeout=60, check=False
    )


def test_an_approval_can_be_finished_with_the_commands_it_names(project: Path) -> None:
    (project / "input.json").write_text(json.dumps(_input()))
    options = ["--store", str(project / "s.sqlite"), "--workflows", str(project / "workflows")]
    started = _tyrocraft(project, "runs", "start", FLOW, "--input", "input.json", *options)
    assert started.returncode == commands.EXIT_SUSPENDED, started.stderr
    resolve, resume = re.findall(r"^  tyrocraft (.*)$", started.stderr, re.M)

    early = _tyrocraft(project, *resume.split())
    assert early.returncode == 4 and "waits for an answer" in early.stderr
    assert _tyrocraft(project, *resolve.split()).returncode == 0
    resumed = _tyrocraft(project, *resume.split())
    assert resumed.returncode == 0, resumed.stderr
    assert "status: succeeded" in resumed.stdout


def test_ctrl_c_cancels_the_run(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Interrupted while the run is under way, without a traceback."""
    ids: List[str] = []

    def interrupted(client: LocalClient, run_id: str, poll: float = 0.2) -> Any:
        _wait_for(lambda: client.get_run(run_id).status == "suspended")
        ids.append(run_id)
        raise KeyboardInterrupt

    monkeypatch.setattr(commands, "_wait", interrupted)
    options = ["--store", str(project / "s.sqlite"), "--workflows", str(project / "workflows")]
    with pytest.raises(SystemExit) as ended:
        cli.main(["runs", "start", FLOW, "--input", json.dumps(_input()), *options])
    assert ended.value.code == 130
    assert capsys.readouterr().err.strip() == f"interrupted: run {ids[0]} is cancelled"


@pytest.mark.parametrize(
    "sigint", [signal.SIG_DFL, signal.SIG_IGN]
)  # ignored after "&" in a script
def test_a_worker_hands_its_runs_back_on_sigterm(
    project: Path, contexts: Callable[[], AppContext], sigint: signal.Handlers
) -> None:
    ctx = contexts()
    ctx.run_worker = False
    run_id = str(runs_uc.start_run(ctx, FLOW, _input()))
    process = subprocess.Popen(
        [sys.executable, "-c", MAIN, "worker", "--store", str(project / "s.sqlite")],
        cwd=project,
        preexec_fn=lambda: signal.signal(signal.SIGINT, sigint),
    )
    try:
        _wait_for(lambda: runs_uc.get_run(ctx, run_id).status == "suspended")
        process.send_signal(signal.SIGTERM)
        assert process.wait(20) == 0
    finally:
        process.kill()
    store = ctx.run_store()
    store.refresh()
    assert (store.find_one(JOBS_COLLECTION, {"run_id": run_id}) or {})["status"] == "queued"
    assert runs_uc.get_run(ctx, run_id).status == "suspended"


OPEN_PAGE = "GET /api/events HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
UNFINISHED = (  # the Studio asks for the body, which never comes
    "POST /api/session HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
    "Content-Length: 9\r\nExpect: 100-continue\r\n\r\n"
)


@pytest.mark.parametrize("name", ["SIGTERM", "SIGINT"])
@pytest.mark.parametrize(
    "request_, answer, cut_off",
    [(OPEN_PAGE, b"200 OK", False), (UNFINISHED, b"100 Continue", True)],
    ids=["page", "unfinished"],
)
def test_a_studio_hands_its_runs_back_while_connections_are_open(
    project: Path,
    contexts: Callable[[], AppContext],
    request_: str,
    answer: bytes,
    cut_off: bool,
    name: str,
) -> None:
    """Docker kills it 10 seconds after SIGTERM."""
    ctx = contexts()
    ctx.run_worker = False
    run_id = str(runs_uc.start_run(ctx, FLOW, _input()))
    log = project / "log"

    def works() -> bool:
        assert process.poll() is None, log.read_text()
        return runs_uc.get_run(ctx, run_id).status == "suspended"

    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    options = ["--no-browser", "--no-login", "--store", str(project / "s.sqlite")]
    with log.open("w") as stderr:
        process = subprocess.Popen(
            [sys.executable, "-c", MAIN, "studio", *options, "--port", str(port)],
            cwd=project,
            stderr=stderr,
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.default_int_handler),
        )
    try:
        _wait_for(works, 90)  # a Studio starts slowly on a busy machine
        with _wait_for(lambda: _connection(port)) as connection:
            connection.sendall(request_.encode())
            assert answer in connection.recv(100)
            process.send_signal(getattr(signal, name))
            process.wait(20)  # less than a page stays open
    finally:
        process.kill()
        process.wait()
    store = ctx.run_store()
    store.refresh()
    assert (store.find_one(JOBS_COLLECTION, {"run_id": run_id}) or {})["status"] == "queued"
    assert ("Traceback" in log.read_text()) is cut_off  # an open page is nothing unusual


def test_no_worker_takes_what_a_stopping_studio_handed_back(
    contexts: Callable[[], AppContext],
) -> None:
    ctx = contexts()
    ids = [_suspended(ctx)]
    ctx.hand_back()
    began = time.monotonic()
    ids.append(str(runs_uc.start_run(ctx, FLOW, _input())))  # by a request that is still open
    assert time.monotonic() - began < 5  # it doesn't wait for a worker
    time.sleep(0.5)
    jobs = ctx.run_store().find(JOBS_COLLECTION)
    assert {job["run_id"]: job["status"] for job in jobs} == dict.fromkeys(ids, "queued")


def test_a_request_that_waits_for_a_worker_ends_when_the_studio_stops(
    contexts: Callable[[], AppContext], monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = contexts()
    monkeypatch.setattr(JobQueue, "claim", lambda *_: None)  # the worker is slow
    ctx.worker()
    request = threading.Thread(target=runs_uc.start_run, args=(ctx, FLOW, _input()))
    request.start()
    request.join(1)
    assert request.is_alive()
    ctx.hand_back()
    request.join(5)
    assert not request.is_alive()


@pytest.mark.parametrize("handling", [{"strategy": "fail"}, {"max_retries": 1}])
def test_a_run_whose_mcp_server_is_starting_is_handed_back(
    project: Path, contexts: Callable[[], AppContext], handling: Dict[str, Any]
) -> None:
    """That its run is cancelled isn't a failure of the server."""
    node = {
        "node_id": "call",
        "node_type": "tool",
        "dependencies": [],
        "tool_config": {"server": "slow", "tool": "any"},
        "input_mapping": {},
        "error_handling": {"strategy": "retry", **handling},
    }
    (project / "workflows" / "call.json").write_text(json.dumps(_workflow(node)))
    ctx = contexts()
    slow = [sys.executable, "-c", "import time; time.sleep(60)"]
    ctx.mcp_servers = {"slow": {"command": slow[0], "args": slow[1:]}}
    run_id = str(runs_uc.start_run(ctx, "call.json", {}))
    _wait_for(lambda: [n for n in runs_uc.get_run(ctx, run_id).nodes if n.status == "running"])
    time.sleep(1)  # it waits for the server
    began = time.monotonic()
    ctx.hand_back()
    ctx.close()
    assert time.monotonic() - began < 6  # nor does it wait for the server any more

    (after := contexts()).run_worker = False
    run = runs_uc.get_run(after, run_id)
    assert (run.status, run.error) == ("running", None)
    [job] = after.run_store().find(JOBS_COLLECTION)
    assert job["status"] == "queued"


def test_a_stop_right_after_a_run_was_cancelled_leaves_no_mcp_server(
    project: Path, contexts: Callable[[], AppContext], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stop cancels the run while it still ends its server."""
    node = {
        "node_id": "call",
        "node_type": "tool",
        "dependencies": [],
        "tool_config": {"server": "slow", "tool": "any"},
        "input_mapping": {},
    }
    (project / "workflows" / "call.json").write_text(json.dumps(_workflow(node)))
    pid = project / "pid"
    script = f"import os, time; open({str(pid)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    closing, aclose = threading.Event(), MCPToolManager.aclose

    async def closes(self: MCPToolManager) -> None:
        closing.set()
        await aclose(self)

    monkeypatch.setattr(MCPToolManager, "aclose", closes)
    ctx = contexts()
    ctx.mcp_servers = {"slow": {"command": sys.executable, "args": ["-c", script]}}
    run_id = str(runs_uc.start_run(ctx, "call.json", {}))
    _wait_for(lambda: pid.exists() and pid.read_text())
    runs_uc.cancel_run(ctx, run_id, "kim")
    assert closing.wait(20)
    time.sleep(0.2)
    began = time.monotonic()
    ctx.hand_back()
    ctx.close()
    assert time.monotonic() - began < 7  # the server has 2 seconds to end by itself
    _wait_for(lambda: not Path(f"/proc/{pid.read_text()}").exists(), 5)


@pytest.mark.parametrize("run_worker", [True, False])
def test_an_app_that_starts_again_works_again(project: Path, run_worker: bool) -> None:
    app = create_app(
        project / "s.sqlite", workflows_dir=project / "workflows", run_worker=run_worker
    )
    ctx: AppContext = app.state.ctx
    with TestClient(app):
        ctx.hand_back()
        app.state.stopping = True
    with TestClient(app):
        assert (ctx.run_worker, app.state.stopping) == (run_worker, False)
        run_id = str(runs_uc.start_run(ctx, FLOW, _input()))
        status = "suspended" if run_worker else "queued"
        _wait_for(lambda: runs_uc.get_run(ctx, run_id).status == status)


def _connection(port: int) -> Any:
    try:
        return socket.create_connection(("127.0.0.1", port), timeout=5)
    except ConnectionRefusedError:
        return None


@pytest.mark.parametrize("flags, works", [([], True), (["--no-worker"], False)])
def test_the_mcp_server_starts_its_worker(
    project: Path, monkeypatch: pytest.MonkeyPatch, flags: List[str], works: bool
) -> None:
    started: List[AppContext] = []
    worker = AppContext.worker
    monkeypatch.setattr(
        AppContext, "worker", lambda ctx, **o: (started.append(ctx), worker(ctx, **o))[1]
    )
    monkeypatch.setattr("mcp.server.mcpserver.MCPServer.run_stdio_async", AsyncMock())
    cli.main(["mcp", "--store", str(project / "s.sqlite"), *flags])
    assert bool(started) is works


@pytest.fixture
def nested(project: Path) -> Path:
    """``parent.json``, whose workflow node runs the workflow that asks a person."""
    definition = json.loads((EXAMPLES_DIR / FLOW).read_text())
    call = {
        "node_id": "call",
        "node_type": "workflow",
        "dependencies": [],
        "workflow_config": {"workflow": FLOW},
        "input_mapping": {name: {"from": f"workflow_input.{name}"} for name in _input()},
        "output_mapping": {"is_workflow_output": True, "consumed_by": []},
    }
    any_object = {"schema": {"source_type": "inline", "inline": {"type": "object"}}}
    parent = {
        "workflow_id": "parent",
        "workflow_name": "Parent",
        "version": "1.0.0",
        "execution_strategy": definition["execution_strategy"],
        "workflow_input": any_object,
        "workflow_output": any_object,
        "nodes": [call],
    }
    (project / "workflows" / "parent.json").write_text(json.dumps(parent))
    return project


def _asked_inside(ctx: AppContext) -> Dict[str, str]:
    """A parent run that waits for the question of its child run."""
    run_id = str(runs_uc.start_run(ctx, "parent.json", _input()))
    [asked] = _wait_for(lambda: escalations_uc.list_escalations(ctx, status=["open"]).escalations)
    assert asked.run_id != run_id
    return {"parent": run_id, "child": asked.run_id, "question": asked.escalation_id}


def test_an_answer_inside_a_child_run_counts_after_a_hand_over(
    nested: Path, contexts: Callable[[], AppContext]
) -> None:
    first = contexts()
    ids = _asked_inside(first)
    first.close()
    second = contexts()
    second.own_runs = set()
    with pytest.raises(Conflict, match=f"waits for an answer to .*{ids['question']}"):
        runs_uc.resume_run(second, ids["parent"])
    _approve(second, ids["child"])
    runs_uc.resume_run(second, ids["parent"])
    _wait_for(lambda: runs_uc.get_run(second, ids["parent"]).status == "succeeded", 15)
    everything = escalations_uc.list_escalations(second).escalations
    assert [e.escalation_id for e in everything] == [ids["question"]]  # not asked again


def test_cancelling_a_left_run_ends_its_child_runs(
    nested: Path, contexts: Callable[[], AppContext]
) -> None:
    first = contexts()
    ids = _asked_inside(first)
    first.close()
    (second := contexts()).run_worker = False
    runs_uc.cancel_run(second, ids["parent"], "kim")
    assert runs_uc.get_run(second, ids["parent"]).status == "cancelled"
    assert runs_uc.get_run(second, ids["child"]).status == "cancelled"
    assert not escalations_uc.list_escalations(second, status=["open", "claimed"]).escalations


def test_a_run_that_ends_while_its_process_closes_is_not_run_again(
    contexts: Callable[[], AppContext], monkeypatch: pytest.MonkeyPatch
) -> None:
    ending, go_on = threading.Event(), threading.Event()
    record = runs_uc.RunLogger.record_payload

    def slowly(self: Any, run_id: str, kind: str, *args: Any, **kwargs: Any) -> Any:
        if kind == "output" and not kwargs.get("node_run_id") and len(args) == 1:
            ending.set()
            go_on.wait(10)
        return record(self, run_id, kind, *args, **kwargs)

    first = contexts()
    run_id = _suspended(first)
    monkeypatch.setattr(runs_uc.RunLogger, "record_payload", slowly)
    _approve(first, run_id)
    assert ending.wait(10)
    closing = threading.Thread(target=first.close)
    closing.start()
    time.sleep(0.2)
    go_on.set()
    closing.join(10)

    second = contexts()
    second.worker()
    _wait_for(
        lambda: (
            (second.run_store().find_one(JOBS_COLLECTION, {"run_id": run_id}) or {})["status"]
            == "done"
        )
    )
    run = runs_uc.get_run(second, run_id)
    assert run.status == "succeeded" and len(run.escalations) == 1
    assert len([n for n in run.nodes if n.node_id == "total"]) == 1


def test_the_mcp_server_ends_on_sigterm_while_its_client_is_connected(project: Path) -> None:
    process = subprocess.Popen(
        [sys.executable, "-c", MAIN, "mcp", "--store", str(project / "s.sqlite")],
        cwd=project,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    try:
        assert process.stdin and process.stdout
        hello = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        }
        process.stdin.write(json.dumps(hello).encode() + b"\n")
        process.stdin.flush()
        assert process.stdout.readline()  # it serves
        process.send_signal(signal.SIGTERM)
        assert process.wait(12) == 0
    finally:
        process.kill()


@pytest.mark.parametrize("held", ["threading.Lock()", "threading._active_limbo_lock"])
def test_a_signal_may_come_while_the_main_thread_holds_a_lock(held: str) -> None:
    """One that closing needs, or that Python needs to start a thread."""
    code = f"""
import os, signal, threading, time
from tyrocraft.cli import _exit_on_signals
lock = {held}
def close():
    with lock:
        print("closed", flush=True)
_exit_on_signals(close)
with lock:
    os.kill(os.getpid(), signal.SIGTERM)
    os.kill(os.getpid(), signal.SIGINT)
    time.sleep(0.01)
time.sleep(60)
"""
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=8)
    assert (done.returncode, done.stdout) == (0, "closed\n"), done.stderr


def test_the_commands_to_go_on_keep_every_option() -> None:
    args = argparse.Namespace(store="s.db", schemas=[Path("a"), Path("b c")], mcp=Path("m.json"))
    run = {"run_id": "r1", "escalations": []}
    text = commands._how_to_go_on(run, args, local=True)
    assert text.endswith("runs resume r1 --store s.db --schemas a --schemas 'b c' --mcp m.json")
