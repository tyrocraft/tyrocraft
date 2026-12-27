"""Workflow nodes: a workflow that runs another workflow as a node (#256)."""

import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import pytest

from agent_framework.application.context import AppContext
from agent_framework.application.workflows import validate_workflow
from agent_framework.core import WorkflowEngine, WorkflowStatusLogger
from agent_framework.core.checkpoints import CheckpointStore
from agent_framework.core.escalations import EscalationStore
from agent_framework.core.functions import FunctionContext
from agent_framework.core.nosql_engine import TinyDBEngine
from agent_framework.core.schema_resolver import SchemaResolver
from agent_framework.core.subworkflows import (
    child_run_id,
    load_workflow_file,
    pinned_config,
    task_node_paths,
)
from agent_framework.core.workflow_exceptions import WorkflowError, WorkflowValidationError
from agent_framework.core.workflow_validator import WorkflowValidator
from agent_framework.tests.records import plain
from agent_framework.tests.test_human_in_the_loop import SchemaClient
from agent_framework.tests.test_resume_runs import _task


def _schema(schema: Dict[str, Any]) -> Dict[str, Any]:
    return {"source_type": "inline", "inline": schema}


def _workflow(workflow_id: str, *nodes: Dict[str, Any], version: str = "1.0.0") -> Dict[str, Any]:
    return {
        "workflow_id": workflow_id,
        "workflow_name": workflow_id.capitalize(),
        "version": version,
        "execution_strategy": "sequential",
        "workflow_input": {"schema": _schema({"type": "object"})},
        "workflow_output": {
            "schema": _schema({"type": "object"}),
            "source_nodes": [nodes[-1]["node_id"]],
        },
        "nodes": list(nodes),
    }


def _double(**extra: Any) -> Dict[str, Any]:
    return {
        "node_id": "double",
        "node_type": "function",
        "dependencies": [],
        "input_mapping": {"x": {"from": "workflow_input.x"}},
        "function_config": {"function": "double"},
        **extra,
    }


def _call(
    file: str, node_id: str = "call", dependencies: Sequence[str] = (), **config: Any
) -> Dict[str, Any]:
    return {
        "node_id": node_id,
        "node_type": "workflow",
        "dependencies": list(dependencies),
        "input_mapping": {"x": {"from": "workflow_input.n"}},
        "workflow_config": {"workflow": file, **config},
    }


def double(data: Dict[str, Any], context: FunctionContext) -> Dict[str, Any]:
    if data["x"] < 0:
        raise ValueError("negative")
    return {"y": data["x"] * 2}


class Setup:
    """A workflows directory with a child workflow, and an engine with a status logger."""

    def __init__(self, tmp_path: Path, *children: Dict[str, Any]):
        self.dir = tmp_path / "workflows"
        self.dir.mkdir()
        for child in children or (_workflow("child", _double()),):
            self.save(child)
        self.store = TinyDBEngine(":memory:")
        self.escalations = EscalationStore(self.store, poll_seconds=0.02)
        self.status = WorkflowStatusLogger(store=self.store)
        self.engine = WorkflowEngine(
            llm_client=SchemaClient(),
            status_logger=self.status,
            escalations=self.escalations,
            workflows_dir=self.dir,
        )
        self.engine.register_function("double", double)

    def save(self, definition: Dict[str, Any]) -> None:
        (self.dir / f"{definition['workflow_id']}.json").write_text(json.dumps(definition))

    def run(self, parent: Dict[str, Any], n: int = 3, run_id: str = "parent") -> Any:
        return self.engine.execute(parent, {"n": n}, run_id=run_id)

    def runs(self) -> Dict[str, Dict[str, Any]]:
        return {run["run_id"]: run for run in plain(self.status.query())}


def test_a_workflow_node_runs_the_workflow_as_a_linked_child_run(tmp_path: Path) -> None:
    setup = Setup(tmp_path)

    result = setup.run(_workflow("parent", _call("child.json")))

    assert result.success, result.error
    assert result.output == {"y": 6}
    child_id = child_run_id("parent", "call")
    child = setup.runs()[child_id]
    assert (child["workflow_id"], child["status"]) == ("child", "succeeded")
    assert (child["parent_run_id"], child["parent_node_id"]) == ("parent", "call")
    node = plain(setup.status.get_node_runs("parent"))[0]
    assert (node["node_type"], node["child_run_id"]) == ("workflow", child_id)
    assert result.node_results["call"].metadata["child_run_id"] == child_id
    # The child's nodes are its own, not nested in the workflow node
    child_nodes = plain(setup.status.get_node_runs(child_id))
    assert [(n["node_id"], n["parent_node_id"]) for n in child_nodes] == [("double", None)]


def test_the_pinned_version_must_match(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    parent = _workflow("parent", _call("child.json", version="2.0.0"))

    valid, errors = setup.engine.validate(parent)
    result = setup.run(parent)

    assert not valid
    assert errors == [
        "Node 'call': Workflow 'child.json' is version '1.0.0', not the pinned '2.0.0'"
    ]
    assert not result.success
    assert "not the pinned '2.0.0'" in str(result.error)
    assert child_run_id("parent", "call") not in setup.runs()


def _typed(version: str = "1.0.0", **y: Any) -> Dict[str, Any]:
    """The child workflow with declared input and output fields."""
    child = _workflow("child", _double(), version=version)
    child["workflow_input"]["schema"] = _schema(
        {"type": "object", "required": ["x"], "properties": {"x": {"type": "number"}}}
    )
    child["workflow_output"]["schema"] = _schema(
        {"type": "object", "properties": {"y": {"type": "number", **y}}}
    )
    return child


def test_another_version_with_the_pinned_schemas_runs_with_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    setup = Setup(tmp_path, _typed())
    config = setup.engine.pin_workflow("child.json")
    parent = _workflow("parent", {**_call("child.json"), "workflow_config": config})
    assert config["version"] == "1.0.0"
    assert setup.run(parent).success
    assert "not the pinned" not in caplog.text

    setup.save(_typed("1.1.0", description="Twice x", title="Y"))

    assert setup.engine.validate(parent) == (True, [])
    result = setup.run(parent, run_id="again")
    assert result.success and result.output == {"y": 6}
    assert caplog.text.count("is version '1.1.0', not the pinned '1.0.0'; it runs") == 1


@pytest.mark.parametrize("version", ["1.0.0", "2.0.0"])
def test_a_changed_schema_fails_before_the_first_node(tmp_path: Path, version: str) -> None:
    setup = Setup(tmp_path, _typed())
    config = setup.engine.pin_workflow("child.json")
    parent = _workflow("parent", {**_call("child.json"), "workflow_config": config})
    setup.save(_typed(version, minimum=0))
    new_hash = setup.engine.pin_workflow("child.json")["output_schema_hash"]

    result = setup.run(parent)

    assert not result.success
    assert f"(version '{version}') has another output schema" in str(result.error)
    assert f"set output_schema_hash to '{new_hash}'" in str(result.error)
    assert ("since the pinned version" in str(result.error)) is (version == "2.0.0")
    assert child_run_id("parent", "call") not in setup.runs()


def test_a_schema_hash_ignores_texts_but_not_fields_named_like_them(tmp_path: Path) -> None:
    def hash_of(schema: Dict[str, Any]) -> str:
        child = _typed()
        child["workflow_input"]["schema"] = _schema(schema)
        return str(pinned_config("child.json", child, SchemaResolver())["input_schema_hash"])

    base: Dict[str, Any] = {
        "type": "object",
        "required": ["title", "x"],
        "properties": {"title": {"type": "string"}, "x": {"enum": [{"title": "a"}]}},
    }
    texts = {
        "required": ["x", "title"],
        "properties": {
            "x": {"enum": [{"title": "a"}], "examples": [1]},
            "title": {"description": "Its name", "type": "string"},
        },
        "title": "Input",
        "type": "object",
    }
    assert hash_of(texts) == hash_of(base)
    renamed = {**base, "properties": {"description": {"type": "string"}, "x": {}}}
    choice = {**base, "properties": {**base["properties"], "x": {"enum": [{"title": "b"}]}}}
    assert len({hash_of(base), hash_of(renamed), hash_of(choice)}) == 3


def test_the_studio_warns_about_a_pinned_workflow(tmp_path: Path) -> None:
    setup = Setup(tmp_path, _typed())
    context = AppContext.from_settings(tmp_path / "store.json", workflows_dir=setup.dir)

    def warnings(file: str = "child.json") -> List[str]:
        node = {**_call(file), "workflow_config": {**config, "workflow": file}}
        described = validate_workflow(context, _workflow("parent", node))
        assert described.valid, described.errors
        assert described.run is not None
        return described.run.warnings

    config = setup.engine.pin_workflow("child.json")
    assert warnings() == []
    setup.save(_typed("1.1.0"))
    assert "Node 'call': Workflow 'child.json' is version '1.1.0'" in warnings()[0]
    setup.save(_typed("1.1.0", minimum=0))
    assert "has another output schema since the pinned version '1.0.0'" in warnings()[0]
    assert "no such workflow" in warnings("gone.json")[0]


def test_a_workflow_must_not_call_itself(tmp_path: Path) -> None:
    loop = _workflow("loop", _call("loop.json"))
    alpha, beta = _workflow("alpha", _call("beta.json")), _workflow("beta", _call("alpha.json"))
    setup = Setup(tmp_path, loop, alpha, beta)

    assert setup.engine.validate(loop)[1] == [
        "Node 'call' workflow 'loop.json' (loop) calls loop: a workflow must not call itself"
    ]
    assert setup.engine.validate(alpha)[1] == [
        "Node 'call' workflow 'beta.json': Node 'call' workflow 'alpha.json' (alpha) calls "
        "alpha -> beta: a workflow must not call itself"
    ]
    assert not setup.run(loop).success


def test_validation_reports_the_child_workflows_problems(tmp_path: Path) -> None:
    broken = _workflow("child", _double(function_config={"function": "missing"}))
    setup = Setup(tmp_path, broken)

    errors = setup.engine.validate(_workflow("parent", _call("child.json")))[1]

    assert errors == [
        "Node 'call' workflow 'child.json': Node 'double' references unknown function "
        "'missing' (register it with register_function)"
    ]


def test_a_failed_child_run_fails_the_node(tmp_path: Path) -> None:
    setup = Setup(tmp_path)

    call = _call("child.json", node_id="call")
    call["error_handling"] = {"strategy": "fail"}
    result = setup.run(_workflow("parent", call), n=-1)

    assert not result.success
    child_id = child_run_id("parent", "call")
    error = result.node_results["call"].error
    assert f"Workflow 'child.json' (run {child_id}) failed" in error
    assert setup.runs()[child_id]["status"] == "failed"
    assert setup.runs()["parent"]["status"] == "failed"


def test_an_unknown_workflow_file_is_reported(tmp_path: Path) -> None:
    setup = Setup(tmp_path)

    errors = setup.engine.validate(_workflow("parent", _call("nope.json")))[1]

    assert errors == ["Node 'call': Cannot load workflow 'nope.json': no such workflow"]


def test_workflow_files_load_from_prebuilt_and_the_directory_only(tmp_path: Path) -> None:
    assert load_workflow_file("prebuilt:clarify_task.json")["workflow_id"] == "clarify_task"
    (tmp_path / "w").mkdir()
    (tmp_path / "outside.json").write_text('{"workflow_id": "x"}')
    with pytest.raises(WorkflowError, match="inside the workflows directory"):
        load_workflow_file("../outside.json", tmp_path / "w")
    with pytest.raises(WorkflowError, match="no workflows directory"):
        load_workflow_file("child.json")
    with pytest.raises(WorkflowError, match="not a workflow definition"):
        (tmp_path / "w" / "list.json").write_text("[]")
        load_workflow_file("list.json", tmp_path / "w")


def test_only_workflow_nodes_have_a_workflow_config() -> None:
    validator = WorkflowValidator()
    missing = _call("child.json")
    del missing["workflow_config"]
    stray = _double(workflow_config={"workflow": "child.json"})

    assert validator.validate_workflow_nodes(_workflow("p", missing))[1] == [
        "Workflow node 'call' is missing workflow_config"
    ]
    assert validator.validate_workflow_nodes(_workflow("p", stray))[1] == [
        "Node 'double' has a workflow_config but is not a workflow node"
    ]


def _human(**extra: Any) -> Dict[str, Any]:
    return {
        "node_id": "ask",
        "node_type": "human",
        "dependencies": ["double"],
        "input_mapping": {"y": {"from": "double.output.y"}},
        "human_config": {
            "title": "Check the result",
            "actions": [{"id": "ok", "label": "OK", "outcome": "continue"}],
        },
        **extra,
    }


def test_a_waiting_child_suspends_its_parent_until_it_is_answered(tmp_path: Path) -> None:
    setup = Setup(tmp_path, _workflow("child", _double(), _human()))
    child_id = child_run_id("parent", "call")
    seen: List[Dict[str, Optional[str]]] = []

    def person() -> None:
        deadline = time.time() + 10
        while not setup.escalations.query(status="open"):
            assert time.time() < deadline, "no escalation was opened"
            time.sleep(0.01)
        escalation = plain(setup.escalations.query(status="open"))[0]
        # The escalation opens just before the runs are recorded as suspended
        while setup.runs()["parent"]["status"] != "suspended":
            assert time.time() < deadline, "the parent run was not suspended"
            time.sleep(0.01)
        runs = setup.runs()
        seen.append({"escalation_run": escalation["run_id"], "parent": runs["parent"]["status"]})
        seen.append({"child": runs[child_id]["status"]})
        setup.escalations.resolve(escalation["escalation_id"], "ok", None, responder="alex")

    thread = threading.Thread(target=person, daemon=True)
    thread.start()
    result = setup.run(_workflow("parent", _call("child.json")))
    thread.join(5)

    assert result.success, result.error
    assert result.output["action"] == "ok"
    assert seen == [
        {"escalation_run": child_id, "parent": "suspended"},
        {"child": "suspended"},
    ]
    runs = setup.runs()
    assert (runs["parent"]["status"], runs[child_id]["status"]) == ("succeeded", "succeeded")


def test_a_rerun_node_starts_a_new_child_run(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    parent = _workflow("parent", _call("child.json"))
    first = setup.run(parent)
    # The same run ID again (e.g. re-run by hand): the finished child run is kept
    second = setup.run(parent)

    first_child = first.node_results["call"].metadata["child_run_id"]
    second_child = second.node_results["call"].metadata["child_run_id"]
    assert first_child == child_run_id("parent", "call")
    assert second_child != first_child


def test_the_run_page_lists_child_runs_and_their_questions(tmp_path: Path) -> None:
    from agent_framework.application import runs
    from agent_framework.application.context import AppContext

    setup = Setup(tmp_path, _workflow("child", _double(), _human()))
    setup.save(parent := _workflow("parent", _call("child.json")))
    ctx = AppContext.from_settings(tmp_path / "status.json", workflows_dir=setup.dir)
    store = ctx.run_store()
    started: List[str] = []
    engine = WorkflowEngine(
        llm_client=SchemaClient(),
        status_logger=runs.RunLogger(store, on_start=started.append),
        escalations=(escalations := EscalationStore(store, poll_seconds=0.02)),
        workflows_dir=setup.dir,
    )
    engine.register_function("double", double)
    shown: List[Any] = []

    def person() -> None:
        deadline = time.time() + 10
        while not escalations.query(status="open"):
            assert time.time() < deadline, "no escalation was opened"
            time.sleep(0.01)
        shown.append(runs.get_run(ctx, "parent"))
        escalation = escalations.query(status="open")[0]
        escalations.resolve(escalation.escalation_id, "ok", None, responder="alex")

    thread = threading.Thread(target=person, daemon=True)
    thread.start()
    assert engine.execute(parent, {"n": 1}, run_id="parent").success
    thread.join(5)

    child_id = child_run_id("parent", "call")
    assert started == ["parent"]  # a child run is not reported as the run started
    run = shown[0]
    assert [(c.run_id, c.parent_node_id) for c in run.children] == [(child_id, "call")]
    assert [(e.run_id, e.node_id) for e in run.escalations] == [(child_id, "ask")]
    assert runs.get_run(ctx, child_id).parent_run_id == "parent"


def test_a_child_run_has_its_parent_runs_tags(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    parent = _workflow("parent", _call("child.json"))
    parent["tags"] = ["dry-run"]

    setup.run(parent)

    assert setup.runs()[child_run_id("parent", "call")]["tags"] == ["dry-run"]


def test_a_suspended_child_run_is_abandoned_only_with_its_parent(tmp_path: Path) -> None:
    store = TinyDBEngine(":memory:")
    escalations = EscalationStore(store)
    old = "2000-01-01T00:00:00+00:00"
    for run_id, parent in (("top", None), ("mid", "top"), ("leaf", "mid")):
        store.insert(
            "workflow_runs",
            {"run_id": run_id, "status": "suspended", "heartbeat_at": old, "parent_run_id": parent},
        )

    assert escalations.mark_abandoned(resumable=lambda run_id: run_id == "top") == []
    assert sorted(escalations.mark_abandoned(resumable=lambda run_id: False)) == [
        "leaf",
        "mid",
        "top",
    ]


# ------------------------------------------------------- resuming a failed run (#355)


def _resumable_setup(tmp_path: Path, down: List[bool]) -> tuple[Setup, List[str], Dict[str, Any]]:
    """A parent whose child runs ``first``, then ``second`` (which fails while ``down``)."""

    def step(data: Dict[str, Any], context: FunctionContext) -> Dict[str, Any]:
        calls.append(context.node_id)
        if context.node_id == "second" and down[0]:
            raise ValueError("down")
        return {"y": data["x"]}

    calls: List[str] = []
    nodes = [
        _double(node_id="first", function_config={"function": "step"}),
        _double(node_id="second", dependencies=["first"], function_config={"function": "step"}),
    ]
    for node in nodes:
        node["error_handling"] = {"strategy": "fail"}
    setup = Setup(tmp_path, _workflow("child", *nodes))
    setup.engine._checkpoints = CheckpointStore(setup.store)
    setup.engine.register_function("step", step)
    call = _call("child.json")
    call["error_handling"] = {"strategy": "retry", "max_retries": 1}
    return setup, calls, _workflow("parent", call)


def test_a_resumed_run_resumes_its_failed_child_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agent_framework.core.node_executor.RETRY_BACKOFF_SECONDS", 0)
    setup, calls, parent = _resumable_setup(tmp_path, down := [True])
    assert not setup.run(parent).success
    assert calls == ["first", "second"] * 2  # the node was retried: a second child run
    assert {child_run_id("parent", "call"), child_run_id("parent", "call", 2)} < set(setup.runs())

    checkpoints = CheckpointStore(setup.store)
    checkpoints.resume("parent", "again")
    calls.clear()
    assert not setup.run(parent, run_id="again").success  # still down
    assert calls == ["second"] * 2

    down[0] = False
    checkpoints.resume("again", "third")
    calls.clear()
    result = setup.run(parent, run_id="third")
    assert result.success, result.error
    assert calls == ["second"]
    assert result.output == {"y": 3}


def test_a_resumed_run_does_not_reuse_a_child_run_with_another_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retried loop called the workflow with 10, then with 20: the first call's ``first``
    succeeded, the second call's failed. Resumed with 20, nothing of 10 is reused (#651)."""
    monkeypatch.setattr("agent_framework.core.node_executor.RETRY_BACKOFF_SECONDS", 0)
    setup, _, _ = _resumable_setup(tmp_path, down := [True])
    seen: List[tuple[str, int]] = []
    generated = iter((10, 20, 20))

    def step(data: Dict[str, Any], context: FunctionContext) -> Dict[str, Any]:
        seen.append((context.node_id, data["x"]))
        if down[0] and (data["x"] == 20 or context.node_id == "second"):
            raise ValueError("down")
        return {"y": data["x"]}

    setup.engine.register_function("step", step)
    setup.engine.register_function("gen", lambda data, context: {"x": next(generated)})
    gen = _double(node_id="gen", function_config={"function": "gen"}, input_mapping={})
    call = _call("child.json", dependencies=["gen"])
    call["input_mapping"] = {"x": {"from": "gen.output.x"}}
    for node in (gen, call):
        node["error_handling"] = {"strategy": "fail"}
    loop = {
        "node_id": "loop",
        "node_type": "loop",
        "dependencies": [],
        "loop_config": {
            "condition_type": "count",
            "count": 1,
            "max_iterations": 1,
            "loop_body": ["gen", "call"],
        },
        "error_handling": {"strategy": "retry", "max_retries": 1},
    }
    parent = _workflow("parent", loop, gen, call)
    assert not setup.run(parent).success
    assert seen == [("first", 10), ("second", 10), ("first", 20)]

    down[0] = False
    seen.clear()
    CheckpointStore(setup.store).resume("parent", "again")
    result = setup.run(parent, run_id="again")
    assert result.success, result.error
    assert seen == [("first", 20), ("second", 20)]


def test_a_changed_child_workflow_reuses_its_unchanged_nodes(tmp_path: Path) -> None:
    setup, calls, parent = _resumable_setup(tmp_path, down := [True])
    setup.run(parent)
    down[0] = False
    child = json.loads((setup.dir / "child.json").read_text())

    def resume(run_id: str, **first: Any) -> List[str]:
        nodes = [{**child["nodes"][0], **first}, child["nodes"][1]]
        setup.save({**child, "workflow_name": "Fixed", "nodes": nodes})
        CheckpointStore(setup.store).resume("parent", run_id)
        calls.clear()
        assert setup.run(parent, run_id=run_id).success
        return list(calls)

    assert resume("renamed", name="Renamed") == ["second"]
    assert resume("fixed", input_mapping={"x": {"from": "workflow_input.x", "default": 1}}) == [
        "first",
        "second",
    ]


def test_a_plan_shows_what_a_child_run_reuses(tmp_path: Path) -> None:
    setup, _, parent = _resumable_setup(tmp_path, [True])
    setup.run(parent)
    resumption = setup.engine.resumption(CheckpointStore(setup.store), setup.status)

    [call] = resumption.plan("parent", parent).nodes

    assert (call["action"], call["reason"]) == ("continue", "not finished")
    assert [(n["node_id"], n["action"]) for n in call["nodes"]] == [
        ("first", "reuse"),
        ("second", "run"),
    ]


def test_a_finished_workflow_node_runs_again_if_its_workflow_changed(tmp_path: Path) -> None:
    setup, calls, parent = _resumable_setup(tmp_path, [False])
    after = _double(node_id="after", dependencies=["call"], function_config={"function": "fail"})
    after["error_handling"] = {"strategy": "fail"}

    def fail(data: Dict[str, Any], context: FunctionContext) -> Dict[str, Any]:
        raise ValueError("down")

    setup.engine.register_function("fail", fail)
    parent = _workflow("parent", *parent["nodes"], after)
    assert not setup.run(parent).success
    checkpoints = CheckpointStore(setup.store)
    resumption = setup.engine.resumption(checkpoints, setup.status)

    def call() -> tuple[str, str]:
        node = resumption.plan("parent", parent).nodes[0]
        return node["action"], node["reason"]

    child = json.loads((setup.dir / "child.json").read_text())
    setup.save({**child, "workflow_name": "Renamed"})
    assert call() == ("reuse", "finished")
    child["nodes"][0]["input_mapping"] = {"x": {"from": "workflow_input.x", "default": 1}}
    setup.save(child)
    assert call() == ("run", "its workflow changed")

    plan = resumption.plan("parent", parent)
    checkpoints.resume("parent", "again", plan.docs, plan.fresh, plan.repeated["parent"])
    calls.clear()
    setup.run(parent, run_id="again")
    assert calls == ["first", "second"]  # the finished child run isn't resumed either


@pytest.mark.parametrize(
    "from_node, expected",
    [
        ("call", ["first", "second"]),  # the child run that failed starts over
        (None, ["second"]),
    ],
)
def test_a_chosen_workflow_node_starts_its_child_run_over(
    tmp_path: Path, from_node: Optional[str], expected: List[str]
) -> None:
    setup, calls, parent = _resumable_setup(tmp_path, down := [True])
    parent["nodes"][0]["error_handling"] = {"strategy": "fail"}
    setup.run(parent)
    down[0] = False
    checkpoints = CheckpointStore(setup.store)
    resumption = setup.engine.resumption(checkpoints, setup.status)
    plan = resumption.plan("parent", parent, from_node)
    assert plan.from_nodes == ["call"]
    checkpoints.resume("parent", "again", plan.docs, plan.fresh, plan.repeated["parent"])
    calls.clear()
    assert setup.run(parent, run_id="again").success
    assert calls == expected


def test_child_runs_of_later_iterations_start_over(tmp_path: Path) -> None:
    setup, calls, parent = _resumable_setup(tmp_path, [False])
    call = {**parent["nodes"][0], "error_handling": {"strategy": "fail"}}
    loop = {
        "node_id": "loop",
        "node_type": "loop",
        "dependencies": [],
        "input_mapping": {},
        "error_handling": {"strategy": "fail"},
        "loop_config": {
            "loop_body": ["call"],
            "condition_type": "count",
            "count": 3,
            "max_iterations": 3,
        },
    }
    parent = _workflow("parent", loop, call)
    broken = [True]

    def fail_in_third(data: Dict[str, Any], context: FunctionContext) -> Dict[str, Any]:
        calls.append(context.node_id)
        if context.node_id == "second" and calls.count("second") == 3 and broken[0]:
            raise ValueError("down")
        return {"y": data["x"]}

    setup.engine.register_function("step", fail_in_third)
    assert not setup.run(parent).success
    assert calls == ["first", "second"] * 3
    checkpoints = CheckpointStore(setup.store)
    plan = setup.engine.resumption(checkpoints, setup.status).plan("parent", parent, "loop/0/call")
    checkpoints.resume("parent", "again", plan.docs, plan.fresh, plan.repeated["parent"])
    broken[0] = False
    calls.clear()
    assert setup.run(parent, run_id="again").success
    assert calls == ["first", "second"] * 3  # neither the finished nor the failed one is reused


# --------------------------------------------------- without an LLM client (#519)


def _modelless(setup: Setup) -> List[int]:
    """Take the engine's client away; the calls of its function ``double``."""
    calls: List[int] = []

    def counted(data: Dict[str, Any], context: FunctionContext) -> Dict[str, Any]:
        calls.append(data["x"])
        return double(data, context)

    setup.engine.set_llm_client(None)
    setup.engine.register_function("double", counted)
    return calls


def test_a_workflow_without_task_nodes_runs_without_a_client(tmp_path: Path) -> None:
    engine = WorkflowEngine()
    engine.register_function("double", double)
    result = engine.execute(_workflow("child", _double()), {"x": 2})
    assert result.success and result.output == {"y": 4}

    setup = Setup(tmp_path)
    calls = _modelless(setup)
    parent = _workflow("parent", _call("child.json"))
    assert setup.engine.preflight(parent, {"n": 3}) == []
    assert setup.run(parent).output == {"y": 6} and calls == [3]


def _branch() -> List[Dict[str, Any]]:
    """A conditional whose untaken branch is a task node."""
    check = {
        "node_id": "check",
        "node_type": "conditional",
        "dependencies": ["double"],
        "conditional_config": {"condition": "workflow_input.n > 100", "if_true": "think"},
    }
    return [check, _task("think")]


@pytest.mark.parametrize(
    ("nodes", "path"),
    [
        ([_task("think", "double")], "think"),
        (_branch(), "think"),
        ([_call("child.json", dependencies=["double"])], "call > think"),
        ([_call("middle.json", dependencies=["double"])], "call > inner > think"),
    ],
    ids=["task", "branch", "child", "grandchild"],
)
def test_a_task_node_without_a_client_fails_before_the_first_node(
    tmp_path: Path, nodes: List[Dict[str, Any]], path: str
) -> None:
    setup = Setup(
        tmp_path,
        _workflow("child", _task("think")),
        _workflow("middle", _call("child.json", "inner")),
    )
    calls = _modelless(setup)
    parent = _workflow(
        "parent", {**_double(), "input_mapping": {"x": {"from": "workflow_input.n"}}}, *nodes
    )

    [error] = setup.engine.preflight(parent, {"n": 3})
    assert f"Task node '{path}' needs a model" in error and "llm_client=" in error
    result = setup.run(parent)
    assert not result.success and error in str(result.error)
    assert calls == [] and result.node_results == {}

    setup.engine.set_llm_client(SchemaClient())
    assert setup.engine.preflight(parent, {"n": 3}) == []


def test_build_without_a_client_says_so(tmp_path: Path) -> None:
    for options in ({}, {"default_model": "m"}):
        with pytest.raises(WorkflowValidationError, match="needs a model.*llm_client="):
            WorkflowEngine(**options).build({})  # type: ignore[arg-type]


def test_task_node_paths_of_an_invalid_definition() -> None:
    def load(config: Dict[str, Any]) -> Dict[str, Any]:
        if config["workflow"] == "missing.json":
            raise WorkflowError("no such workflow")
        return _workflow("loop", _call("loop.json"), _task("think"))

    assert task_node_paths(None, load) == task_node_paths({"nodes": "x"}, load) == []
    nodes = ["x", _call("missing.json"), _call("loop.json", "again")]
    assert task_node_paths({"workflow_id": "w", "nodes": nodes}, load) == ["again > think"]
