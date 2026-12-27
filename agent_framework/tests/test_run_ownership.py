"""Who goes on with a run whose process has ended (#616, #574, #608, #620)."""

import json
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List
from unittest.mock import AsyncMock

import pytest

from agent_framework import cli
from agent_framework.application import escalations as escalations_uc
from agent_framework.application import runs as runs_uc
from agent_framework.application.context import AppContext
from agent_framework.application.errors import Conflict
from agent_framework.interfaces import commands
from agent_framework.interfaces.client import LocalClient
from agent_framework.runtime.worker import JOBS_COLLECTION
from agent_framework.tests.test_example_workflows import EXAMPLES_DIR

FLOW = "expense_approval.json"
MAIN = "from agent_framework.cli import main; main()"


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


def _agent_framework(project: Path, *args: str) -> "subprocess.CompletedProcess[str]":
    command = [sys.executable, "-c", MAIN, *args]
    return subprocess.run(
        command, cwd=project, capture_output=True, text=True, timeout=60, check=False
    )


def test_an_approval_can_be_finished_with_the_commands_it_names(project: Path) -> None:
    (project / "input.json").write_text(json.dumps(_input()))
    options = ["--store", str(project / "s.sqlite"), "--workflows", str(project / "workflows")]
    started = _agent_framework(project, "runs", "start", FLOW, "--input", "input.json", *options)
    assert started.returncode == commands.EXIT_SUSPENDED, started.stderr
    resolve, resume = re.findall(r"^  agent-framework (.*)$", started.stderr, re.M)

    early = _agent_framework(project, *resume.split())
    assert early.returncode == 4 and "waits for an answer" in early.stderr
    assert _agent_framework(project, *resolve.split()).returncode == 0
    resumed = _agent_framework(project, *resume.split())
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


def test_a_worker_hands_its_runs_back_on_sigterm(
    project: Path, contexts: Callable[[], AppContext]
) -> None:
    ctx = contexts()
    ctx.run_worker = False
    run_id = str(runs_uc.start_run(ctx, FLOW, _input()))
    process = subprocess.Popen(
        [sys.executable, "-c", MAIN, "worker", "--store", str(project / "s.sqlite")],
        cwd=project,
    )
    try:
        _wait_for(lambda: runs_uc.get_run(ctx, run_id).status == "suspended")
        process.send_signal(signal.SIGTERM)
        assert process.wait(15) == 0
    finally:
        process.kill()
    store = ctx.run_store()
    store.refresh()
    assert (store.find_one(JOBS_COLLECTION, {"run_id": run_id}) or {})["status"] == "queued"
    assert runs_uc.get_run(ctx, run_id).status == "suspended"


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
