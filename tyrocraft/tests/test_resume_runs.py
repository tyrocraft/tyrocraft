"""Resuming a failed, cancelled or abandoned run as a new one (#355), through the use cases."""

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, Iterator, List

import pytest

from tyrocraft.application import analytics as analytics_uc
from tyrocraft.application import escalations as escalations_uc
from tyrocraft.application import events as events_uc
from tyrocraft.application import runs as uc
from tyrocraft.application.context import AppContext
from tyrocraft.application.errors import Conflict, Invalid, NotFound, Unavailable
from tyrocraft.core.checkpoints import CHECKPOINTS_COLLECTION, CheckpointStore
from tyrocraft.core.status_logger import WorkflowStatusLogger, current_node_run_id
from tyrocraft.dry_run import DryRunClient


class Model:
    """A dry run's answers from a real client, which fails while ``down``."""

    def __init__(self) -> None:
        self.down = False
        self.requests = 0
        answer = DryRunClient().chat.completions.create

        def create(**request: Any) -> Any:
            if self.down:
                raise RuntimeError("down")
            self.requests += 1
            return answer(**request)

        self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))


@pytest.fixture
def model() -> Model:
    return Model()


def _task(node_id: str, *dependencies: str) -> Dict[str, Any]:
    inline = {"source_type": "inline", "inline": {"type": "object"}}
    return {
        "node_id": node_id,
        "node_type": "task",
        "dependencies": list(dependencies),
        "input_mapping": {},
        "output_mapping": {},
        "error_handling": {"strategy": "fail"},
        "agent_component": {
            "input_schema": inline,
            "output_schema": inline,
            "system_prompt": {
                "source_type": "inline",
                "inline": f"You are the {node_id} step of a test workflow; answer briefly.",
            },
            "model_requirements": {
                "required_capabilities": ["reasoning"],
                "reasoning_depth": "basic",
            },
        },
    }


ASK = {
    "node_id": "ask",
    "node_type": "human",
    "dependencies": ["first"],
    "input_mapping": {},
    "human_config": {
        "title": "Go on?",
        "actions": [{"id": "ok", "label": "OK", "outcome": "continue"}],
    },
}


@pytest.fixture
def ctx(tmp_path: Path, model: Model) -> Iterator[AppContext]:
    """A project with workflow ``w.json``: task ``first``, human ``ask``, task ``last``."""
    inline = {"source_type": "inline", "inline": {"type": "object"}}
    (tmp_path / "workflows").mkdir()
    workflow = {
        "workflow_id": "tasks",
        "workflow_name": "Tasks",
        "version": "1.0.0",
        "execution_strategy": "sequential",
        "workflow_input": {"schema": inline},
        "workflow_output": {"schema": inline},
        "nodes": [_task("first"), ASK, _task("last", "ask")],
    }
    (tmp_path / "workflows" / "w.json").write_text(json.dumps(workflow))
    ctx = AppContext.from_settings(
        tmp_path / "status.sqlite",
        workflows_dir=tmp_path / "workflows",
        llm_client=model,
        default_model="m",
        mcp_servers={"mail": {"command": "mail", "side_effects": ["send"]}},
    )
    yield ctx
    ctx.close()


def _wait_for(check: Callable[[], Any]) -> Any:
    deadline = time.monotonic() + 15
    while not (value := check()):
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)
    return value


def _status(ctx: AppContext, run_id: str, status: str) -> Any:
    return _wait_for(lambda: (r := uc.get_run(ctx, run_id)).status == status and r)


def _answer(ctx: AppContext, run_id: str) -> None:
    [escalation] = _wait_for(
        lambda: [e for e in uc.get_run(ctx, run_id).escalations if e.status == "open"]
    )
    escalations_uc.act_on_escalation(
        ctx, escalation.escalation_id, "resolve", "alex", "ok", None, None
    )


def _failed_run(ctx: AppContext, model: Model) -> str:
    """A run that failed at ``last``, after a person answered."""
    run_id = uc.start_run(ctx, "w.json", {})
    _status(ctx, run_id, "suspended")
    model.down = True
    _answer(ctx, run_id)
    _status(ctx, run_id, "failed")
    model.down = False
    return run_id


def test_a_failed_run_is_resumed_as_a_new_linked_run(ctx: AppContext, model: Model) -> None:
    run_id = _failed_run(ctx, model)
    failed = uc.get_run(ctx, run_id)
    assert failed.resumable and failed.resume_warnings == [] and model.requests == 1

    resumed = uc.resume_run(ctx, run_id)

    run = _status(ctx, resumed.run_id, "succeeded")
    assert resumed.run_id != run_id
    assert resumed.resumed_from == run.resumed_from == run_id
    assert model.requests == 2  # only the last node asked the model
    assert [node.node_id for node in run.nodes] == ["last"]
    # The page shows the restored nodes and answers too
    assert {n.id: n.status for n in run.graph.nodes if n.id in ("first", "ask", "last")} == {
        "first": "succeeded",
        "ask": "succeeded",
        "last": "succeeded",
    }
    assert [e.run_id for e in run.escalations] == [run_id]
    assert not run.resumable
    assert uc.get_run(ctx, run_id).status == "failed"  # as it was, still resumable
    with pytest.raises(Conflict, match="is succeeded: nothing to resume"):
        uc.resume_run(ctx, resumed.run_id)


def test_a_cancelled_run_asks_again(ctx: AppContext, model: Model) -> None:
    run_id = uc.start_run(ctx, "w.json", {})
    _status(ctx, run_id, "suspended")
    with pytest.raises(Conflict, match="waits for an answer"):
        uc.resume_run(ctx, run_id)
    uc.cancel_run(ctx, run_id, "alex")
    assert _status(ctx, run_id, "cancelled").resumable

    new_run_id = uc.resume_run(ctx, run_id).run_id
    _answer(ctx, new_run_id)

    _status(ctx, new_run_id, "succeeded")
    assert model.requests == 2


def test_an_abandoned_run_is_resumed(ctx: AppContext, model: Model) -> None:
    run_id = _failed_run(ctx, model)
    ctx.run_store().update("workflow_runs", {"run_id": run_id}, {"status": "abandoned"})
    _status(ctx, uc.resume_run(ctx, run_id).run_id, "succeeded")


def test_a_run_without_checkpoints_is_refused(ctx: AppContext, model: Model) -> None:
    run_id = _failed_run(ctx, model)
    store = ctx.run_store()
    events_uc.prune_events_due(ctx, every=0)
    assert uc.get_run(ctx, run_id).resumable  # not old enough
    store.update(CHECKPOINTS_COLLECTION, {"run_id": run_id}, {"saved_at": "2000-01-01"})
    events_uc.prune_events_due(ctx, every=0)
    assert not uc.get_run(ctx, run_id).resumable
    with pytest.raises(Conflict, match="has no checkpoints to resume from"):
        uc.resume_run(ctx, run_id)


def test_a_child_run_is_not_resumed_by_itself(ctx: AppContext) -> None:
    status = WorkflowStatusLogger(store=ctx.run_store())
    status.workflow_started("child", {"workflow_id": "w"}, parent=("parent", "call"))
    status.workflow_finished("child", False)
    CheckpointStore(ctx.run_store()).mark_started("child", {"workflow_id": "w"}, {})
    with pytest.raises(Conflict, match="part of run 'parent'"):
        uc.resume_run(ctx, "child")


def test_resuming_warns_of_side_effects_it_may_repeat(ctx: AppContext, model: Model) -> None:
    run_id = _failed_run(ctx, model)
    status = WorkflowStatusLogger(store=ctx.run_store())
    nodes: List[Any] = status.get_node_runs(run_id)
    by_id = {node.node_id: node.node_run_id for node in nodes}
    for node_id, tool, outcome in (
        ("first", "send", "succeeded"),  # not run again
        ("last", "send", "succeeded"),
        ("last", "send", "failed"),
        ("last", "send", "denied"),  # never ran
        ("last", "read", "succeeded"),  # no side effects
    ):
        token = current_node_run_id.set(by_id[node_id])
        call = {"node_id": node_id, "server": "mail", "tool": tool, "status": outcome}
        status.tool_called(run_id, call)
        current_node_run_id.reset(token)

    expected = [
        "Node 'last' runs again and may repeat what it already did with mail/send (2 calls)"
    ]
    assert uc.get_run(ctx, run_id).resume_warnings == expected
    assert uc.resume_run(ctx, run_id).warnings == expected


def test_a_call_is_counted_once_however_often_its_child_run_was_retried(
    ctx: AppContext, model: Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tyrocraft.core.node_executor.RETRY_BACKOFF_SECONDS", 0)
    child = json.loads((ctx.workflows_dir / "w.json").read_text())
    child["nodes"] = [_task("first"), _task("last", "first")]
    (ctx.workflows_dir / "w.json").write_text(json.dumps(child))
    answer = model.chat.completions.create

    def once(**request: Any) -> Any:
        try:
            return answer(**request)
        finally:
            model.down = True

    model.chat.completions.create = once
    call = {
        "node_id": "call",
        "node_type": "workflow",
        "dependencies": [],
        "input_mapping": {},
        "workflow_config": {"workflow": "w.json"},
        "error_handling": {"strategy": "retry", "max_retries": 2},
    }
    parent = {**child, "workflow_id": "parent", "nodes": [call]}
    (ctx.workflows_dir / "parent.json").write_text(json.dumps(parent))
    run_id = uc.start_run(ctx, "parent.json", {})
    _status(ctx, run_id, "failed")
    status = WorkflowStatusLogger(store=ctx.run_store())
    children = status.child_runs(run_id)
    assert len(children) == 3
    [first] = [n for n in status.get_node_runs(children[0].run_id) if n.node_id == "first"]
    token = current_node_run_id.set(first.node_run_id)
    booked = {"node_id": "first", "server": "mail", "tool": "send", "status": "succeeded"}
    status.tool_called(children[0].run_id, booked)
    current_node_run_id.reset(token)

    plan = uc.resume_plan(ctx, run_id, from_node="call")
    [warning] = plan.warnings
    assert "'first' runs again" in warning and "(1 call)" in warning


# ------------------------------------------------------ with a changed workflow


def _save(ctx: AppContext, file: str, **changes: Any) -> None:
    """``w.json`` as ``file``, version 1.1.0; ``changes``: workflow fields, or
    ``node_id={...}`` merged into that node."""
    assert ctx.workflows_dir is not None
    workflow = json.loads((ctx.workflows_dir / "w.json").read_text())
    for node in workflow["nodes"]:
        node.update(changes.pop(node["node_id"], {}))
    workflow.update({"version": "1.1.0", **changes})
    (ctx.workflows_dir / file).write_text(json.dumps(workflow))


def _prompt(node_id: str) -> Dict[str, Any]:
    """The node with another prompt."""
    component = _task(node_id)["agent_component"]
    prompt = {
        "source_type": "inline",
        "inline": "You are the fixed step of a test workflow; answer in detail.",
    }
    return {"agent_component": {**component, "system_prompt": prompt}}


def _actions(ctx: AppContext, run_id: str, file: str) -> Dict[str, str]:
    return {n.node_id: n.action for n in uc.resume_plan(ctx, run_id, file).nodes}


def test_a_fixed_node_runs_again_and_those_before_it_do_not(ctx: AppContext, model: Model) -> None:
    run_id = _failed_run(ctx, model)
    _save(ctx, "fixed.json", last=_prompt("last"))

    plan = uc.resume_plan(ctx, run_id, "fixed.json")
    assert [(n.node_id, n.action) for n in plan.nodes] == [
        ("first", "reuse"),
        ("ask", "reuse"),
        ("last", "run"),
    ]
    assert {(f.file, f.version) for f in plan.files} == {
        ("w.json", "1.0.0"),
        ("fixed.json", "1.1.0"),
    }
    assert plan.version == "1.1.0" and uc.resume_plan(ctx, run_id).version == "1.0.0"
    assert model.requests == 1  # a preview starts nothing

    run = _status(ctx, uc.resume_run(ctx, run_id, "fixed.json").run_id, "succeeded")
    assert (run.version, run.resumed_from) == ("1.1.0", run_id)
    assert [node.node_id for node in run.nodes] == ["last"]
    assert model.requests == 2


def test_everything_after_a_changed_node_runs_again(ctx: AppContext, model: Model) -> None:
    run_id = _failed_run(ctx, model)
    _save(ctx, "fixed.json", first=_prompt("first"))
    assert _actions(ctx, run_id, "fixed.json") == {"first": "run", "ask": "run", "last": "run"}

    new_run_id = uc.resume_run(ctx, run_id, "fixed.json").run_id
    waiting = _status(ctx, new_run_id, "suspended")  # it asks again
    assert [e.status for e in waiting.escalations] == ["open"]  # without the old answer
    assert "succeeded" not in [n.status for n in waiting.graph.nodes if n.id in ("ask", "last")]
    _answer(ctx, new_run_id)
    run = _status(ctx, new_run_id, "succeeded")
    assert [node.node_id for node in run.nodes] == ["first", "ask", "last"]


CONSTRAINTS = {
    "domain": None,
    "tone": None,
    "audience": None,
    "other_constraints": [],
    "token_budget": None,
}


@pytest.mark.parametrize(
    "changes, first",
    [
        (
            {
                "first": {
                    "name": "Renamed",
                    "description": "Another description",
                    "timeout": {"value": 5},
                }
            },
            "reuse",
        ),
        ({"workflow_name": "Renamed"}, "reuse"),
        ({"global_config": {"default_execution_config": {"max_tokens": 900}}}, "reuse"),
        ({"global_config": {"default_execution_config": {"temperature": 0.5}}}, "run"),
        ({"inherited_constraints": {**CONSTRAINTS, "token_budget": 90000}}, "reuse"),
        ({"inherited_constraints": {**CONSTRAINTS, "tone": "formal"}}, "run"),
    ],
)
def test_only_changes_that_affect_results_count(
    ctx: AppContext, model: Model, changes: Dict[str, Any], first: str
) -> None:
    run_id = _failed_run(ctx, model)
    _save(ctx, "fixed.json", **changes)
    assert _actions(ctx, run_id, "fixed.json")["first"] == first


def test_a_person_who_answered_is_not_asked_again_for_a_new_auto_reject(
    ctx: AppContext, model: Model
) -> None:
    run_id = _failed_run(ctx, model)
    _save(ctx, "fixed.json", ask={"human_config": {**ASK["human_config"], "auto_reject": []}})
    assert _actions(ctx, run_id, "fixed.json")["ask"] == "reuse"


def test_random_checks_of_a_switch_do_not_run_it_again(
    ctx: AppContext, model: Model, tmp_path: Path
) -> None:
    config: Dict[str, Any] = {"switch_field": "workflow_input.type", "cases": {"travel": "ask"}}
    route = {
        "node_id": "route",
        "node_type": "switch",
        "dependencies": ["first"],
        "switch_config": config,
    }
    path = tmp_path / "workflows" / "w.json"
    workflow = json.loads(path.read_text())
    first, _, last = workflow["nodes"]
    workflow["nodes"] = [first, route, {**ASK, "dependencies": []}, {**last}]
    workflow["nodes"][-1]["dependencies"] = ["route"]
    path.write_text(json.dumps(workflow))
    run_id = uc.start_run(ctx, "w.json", {"type": "travel"})
    _status(ctx, run_id, "suspended")
    model.down = True
    _answer(ctx, run_id)
    _status(ctx, run_id, "failed")
    config["control"] = {"cases": {"gift": "ask"}, "share": 0.2}
    path.with_name("fixed.json").write_text(json.dumps(workflow))
    assert _actions(ctx, run_id, "fixed.json")["route"] == "reuse"


def test_an_edited_prompt_file_changes_the_node(
    ctx: AppContext, model: Model, tmp_path: Path
) -> None:
    prompt = tmp_path / "prompts" / "first" / "system.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("You are the first step of a test workflow; answer briefly.")
    ctx.prompt_dirs = [tmp_path / "prompts"]
    component = _task("first")["agent_component"]
    source = {"source_type": "file", "file_path": "first/system.md"}
    _save(ctx, "w.json", first={"agent_component": {**component, "system_prompt": source}})
    run_id = _failed_run(ctx, model)
    assert _actions(ctx, run_id, "w.json")["first"] == "reuse"

    prompt.write_text("You are the fixed first step of a test workflow; answer in detail.")

    node = uc.resume_plan(ctx, run_id).nodes[0]
    assert (node.action, node.reason) == ("run", "prompt first/system.md changed")


def test_another_workflow_is_refused(ctx: AppContext, model: Model) -> None:
    run_id = _failed_run(ctx, model)
    _save(ctx, "other.json", workflow_id="other")
    with pytest.raises(Invalid, match="is workflow 'other', the run is of 'tasks'"):
        uc.resume_run(ctx, run_id, "other.json")
    with pytest.raises(NotFound):
        uc.resume_run(ctx, run_id, "missing.json")
    _save(ctx, "broken.json", last={"dependencies": ["nowhere"]})
    with pytest.raises(Invalid):
        uc.resume_plan(ctx, run_id, "broken.json")


def test_a_finished_node_that_runs_again_is_warned_of(ctx: AppContext, model: Model) -> None:
    run_id = _failed_run(ctx, model)
    [first] = [n for n in uc.get_run(ctx, run_id).nodes if n.node_id == "first"]
    status = WorkflowStatusLogger(store=ctx.run_store())
    token = current_node_run_id.set(first.node_run_id)
    call = {"node_id": "first", "server": "mail", "tool": "send", "status": "succeeded"}
    status.tool_called(run_id, call)
    current_node_run_id.reset(token)
    _save(ctx, "fixed.json", first=_prompt("first"))
    assert uc.resume_plan(ctx, run_id).warnings == []
    [warning] = uc.resume_plan(ctx, run_id, "fixed.json").warnings
    assert "'first' runs again and may repeat what it already did with mail/send" in warning


# ------------------------------------------------------ from an earlier node (#358)


def test_a_run_resumes_from_an_earlier_node(ctx: AppContext, model: Model) -> None:
    run_id = _failed_run(ctx, model)
    plan = uc.resume_plan(ctx, run_id, from_node="ask")
    assert (plan.from_node, plan.from_nodes) == ("ask", ["first", "ask"])
    assert [(n.node_id, n.action) for n in plan.nodes] == [
        ("first", "reuse"),
        ("ask", "run"),
        ("last", "run"),
    ]

    new_run_id = uc.resume_run(ctx, run_id, from_node="ask").run_id
    waiting = _status(ctx, new_run_id, "suspended")  # it asks again
    assert [e.status for e in waiting.escalations] == ["open"]
    _answer(ctx, new_run_id)
    run = _status(ctx, new_run_id, "succeeded")
    assert [node.node_id for node in run.nodes] == ["ask", "last"]
    # What was restored counts once, also for whether lessons help
    assert [
        analytics_uc.node_analysis(ctx, "tasks", node_id, None).executions
        for node_id in ("first", "last")
    ] == [1, 2]

    with pytest.raises(Invalid, match="can't be resumed from 'last': choose one of first, ask"):
        uc.resume_run(ctx, run_id, from_node="last")


def test_an_earlier_node_and_a_changed_version_go_together(ctx: AppContext, model: Model) -> None:
    run_id = _failed_run(ctx, model)
    _save(ctx, "fixed.json", last=_prompt("last"))
    plan = uc.resume_plan(ctx, run_id, "fixed.json", "first")
    assert [(n.action, n.reason) for n in plan.nodes] == [
        ("run", "chosen to run again"),
        ("run", "after first, which runs again"),
        ("run", "after first, which runs again"),
    ]
    assert plan.version == "1.1.0"


def test_without_a_model_only_workflows_without_task_nodes_resume(
    ctx: AppContext, model: Model
) -> None:
    """Like new runs (#519); also when only the human node is left to run."""
    needs_model = _failed_run(ctx, model)
    path = Path(str(ctx.workflows_dir)) / "w.json"
    only_human = {**json.loads(path.read_text()), "workflow_id": "human"}
    only_human["nodes"] = [{**ASK, "dependencies": []}]
    (path.parent / "human.json").write_text(json.dumps(only_human))
    ctx.llm_client = None

    with pytest.raises(Unavailable, match="No model configured, but task node 'first'"):
        uc.resume_run(ctx, needs_model)
    with pytest.raises(Unavailable, match="No model configured"):
        uc.resume_run(ctx, needs_model, "w.json")

    run_id = uc.start_run(ctx, "human.json", {})
    _status(ctx, run_id, "suspended")
    uc.cancel_run(ctx, run_id, "alex")
    _status(ctx, run_id, "cancelled")
    resumed = uc.resume_run(ctx, run_id).run_id
    _answer(ctx, resumed)
    run = _status(ctx, resumed, "succeeded")
    assert "dry-run" not in run.tags


def test_a_queued_run_whose_model_is_gone_fails(ctx: AppContext) -> None:
    definition = json.loads((Path(str(ctx.workflows_dir)) / "w.json").read_text())
    spec = {"definition": definition, "workflow_input": {}, "dry_run": False}
    WorkflowStatusLogger(store=ctx.run_store()).workflow_queued("queued", definition)
    ctx.llm_client = None

    with pytest.raises(Unavailable, match="No model configured"):
        asyncio.run(uc.execute_job(ctx, {"run_id": "queued", "spec": spec}))

    run = uc.get_run(ctx, "queued")
    assert run.status == "failed" and "No model configured" in str(run.error)


def test_a_dry_run_stays_one_however_often_it_is_resumed(
    ctx: AppContext, model: Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also with a changed file, which doesn't say that the run is a dry run."""
    monkeypatch.setattr(uc, "DryRunClient", lambda: model)
    model.down = True
    run_id = uc.start_run(ctx, "w.json", {}, dry_run=True)
    for file in ("w.json", None):
        assert "dry-run" in _status(ctx, run_id, "failed").tags
        run_id = uc.resume_run(ctx, run_id, file).run_id
    assert "dry-run" in _status(ctx, run_id, "failed").tags
