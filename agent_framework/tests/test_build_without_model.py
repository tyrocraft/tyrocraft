"""Building workflows that run without a model (``without_model``, #531)."""

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import pytest

pytest.importorskip("mcp")

from fastapi.testclient import TestClient  # noqa: E402

from agent_framework.basic_tools_server import build_server  # noqa: E402
from agent_framework.core import (  # noqa: E402
    PREBUILT_WORKFLOWS_DIR,
    SchemaLoader,
    WorkflowEngine,
    get_workflow_builder_definition,
)
from agent_framework.core.functions import (  # noqa: E402
    FunctionContext,
    FunctionError,
    choose_plan_function,
)
from agent_framework.core.workflow_validator import WorkflowValidator  # noqa: E402
from agent_framework.studio import create_app  # noqa: E402
from agent_framework.tests.studio_helpers import _built, _say, _start  # noqa: E402
from agent_framework.tests.test_bpmn import element, flows, process  # noqa: E402
from agent_framework.tests.test_control_flow import (  # noqa: E402
    NUMBER,
    STRING,
    Run,
    branch,
    by_id,
    control,
    subtask,
)
from agent_framework.tests.test_mappings import CONVERT, reading  # noqa: E402
from agent_framework.tests.test_workflow_build import (  # noqa: E402
    CLARIFIER_OUTPUT,
    MODELS,
    _request,
    builder_responder,
    scripted_llm,
)

ADD_VAT = reading(
    subtask("add_vat", {}, {"results": {"type": "array"}}, final=True),
    expressions={"value": ["(${workflow_input.amount}) * 1.19"]},
)
WRITE = subtask("write_mail", {"topic": "workflow_input.topic"}, {"text": STRING}, final=True)
PLANNED = ("subtask_id", "description", "operation_type", "estimated_complexity", "dependencies")
HINTS = {
    "can_fail_gracefully": False,
    "critical_for_success": True,
    "parallel_candidate": False,
}
#: The builder's steps per subtask
PER_STEP = {"method_recommender", "tool_selector", "rice_prompt_builder", "model_recommender"}


class Build:
    """A build with scripted answers: which nodes asked the LLM (``asked``), with which input,
    and its result. ``tools``: the tool of each step, planned by the decomposer, or with a
    given ``plan`` assigned to it (a ``str`` without "/" is the reason why there is none).
    ``corrected``: the subtasks as the designer corrects them (default: as they were).
    ``workflows``: the recommended workflow of each step; ``engine``: more engine options."""

    def __init__(
        self,
        enriched: List[Dict[str, Any]],
        tools: Optional[Dict[str, str]] = None,
        control_flow: Sequence[Dict[str, Any]] = (),
        designed: Sequence[Dict[str, Any]] = (),
        servers: bool = True,
        workflows: Optional[Dict[str, str]] = None,
        corrected: Optional[List[Dict[str, Any]]] = None,
        engine: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ):
        self.asked: List[str] = []
        self.inputs: Dict[str, Any] = {}
        base = builder_responder(["RICE"])
        tools = tools or {}
        workflows = workflows or {}

        def respond(node_id: str, generated: Any) -> Any:
            self.asked.append(node_id)
            data = _request.get().rsplit("## Input Data\n\n```json", 1)[1].split("```", 1)[0]
            self.inputs[node_id] = json.loads(data)
            if node_id == "method_recommender":
                generated["recommendation"]["primary_method"] = "RICE"
                return generated
            if node_id == "recommend_workflows":
                files = dict.fromkeys(workflows.values())
                return {"recommendations": [{"workflow": f, "reason": "It fits"} for f in files]}
            if node_id == "assign_tools":
                return {
                    "assignments": [
                        {"subtask_id": step, "reason": "It fits", "tool": tool}
                        if "/" in tool
                        else {"subtask_id": step, "reason": tool}
                        for step, tool in tools.items()
                    ]
                }
            if node_id == "correct_contracts":
                answer: Dict[str, Any] = self.inputs[node_id]["previous_answer"]
                if corrected is None:
                    return answer
                steps = [{**step, "orchestration_hints": HINTS} for step in corrected]
                return {**answer, "enriched_subtasks": steps}
            generated = base(node_id, generated)
            if node_id == "decompose_task":
                planned = [{key: s[key] for key in PLANNED} for s in enriched]
                for step in planned:
                    if tool := tools.get(step["subtask_id"]):
                        step["tool"] = tool
                    if file := workflows.get(step["subtask_id"]):
                        step["workflow"] = file
                generated["execution_plan"] = {
                    "type": "dag",
                    "subtasks": planned,
                    "control_flow": list(control_flow),
                }
            elif node_id == "design_contracts":
                generated["enriched_subtasks"] = [
                    {**step, "orchestration_hints": HINTS} for step in enriched
                ]
                generated["control_flow"] = list(designed)
            elif node_id == "tool_selector":
                generated["selected_tools"] = []
                generated.pop("max_tool_calls", None)
            return generated

        options = {"mcp_servers": {"basic-tools": build_server()} if servers else None}
        self.engine = WorkflowEngine(
            default_model="gpt-4",
            llm_client=scripted_llm(get_workflow_builder_definition(), respond),
            **{**options, **(engine or {})},
        )
        self.result = self.engine.build(CLARIFIER_OUTPUT, available_models=MODELS, **kwargs)
        self.definition = (self.result.output or {}).get("workflow_definition")


def node_types(definition: Dict[str, Any]) -> Dict[str, str]:
    return {node["node_id"]: node["node_type"] for node in definition["nodes"]}


def test_a_workflow_of_tools_runs_without_a_client() -> None:
    steps = [
        reading(subtask("convert", {}, {"value": NUMBER}), **CONVERT),
        reading(
            subtask("total", {}, {"sum": NUMBER}, final=True, dependencies=["each"]),
            numbers={"from": "each.output.results", "transform": "*.convert.value"},
        ),
    ]
    build = Build(
        steps,
        {"convert": "basic-tools/convert_units", "total": "basic-tools/aggregate"},
        [control("each", "for_each", steps=["convert"])],
        [{"control_id": "each", "expression": "workflow_input.distances"}],
        without_model=True,
    )
    assert build.result.success, build.result.error
    assert build.asked == ["decompose_task", "design_contracts"]
    assert build.inputs["decompose_task"]["without_model"] is True
    assert node_types(build.definition) == {"convert": "tool", "total": "tool", "each": "loop"}
    engine = WorkflowEngine(mcp_servers={"basic-tools": build_server()})
    run = engine.execute(build.definition, {"distances": [1, 2.5]})
    assert run.success and run.output["sum"] == 3500, run.error


def test_all_steps_that_need_a_model_are_named() -> None:
    misfit = subtask("compute", {"formula": "workflow_input.formula"}, {})
    build = Build(
        [ADD_VAT, misfit, WRITE],
        {"add_vat": "basic-tools/calculate", "compute": "basic-tools/calculate"},
        without_model=True,
    )
    assert not build.result.success
    assert build.asked == ["decompose_task", "design_contracts"]
    validation = build.result.output["validation"]
    assert not validation["is_valid"] and validation["warnings"] == []
    compute, write = validation["errors"]
    assert compute.startswith("Step 'compute' (Do the work of compute) needs a model: ")
    assert "can't call the tool 'basic-tools/calculate': it has no parameters" in compute
    assert write.endswith("needs a model: it is not a single call of one of the available tools")
    assert compute in build.result.error and write in build.result.error
    # The definition stays usable: valid but for its need of a model
    types = node_types(build.definition)
    assert types == {"add_vat": "tool", "compute": "task", "write_mail": "task"}
    assert WorkflowValidator(SchemaLoader()).validate(build.definition) == (True, [])


def test_without_tools_the_build_fails_before_the_contracts() -> None:
    build = Build([ADD_VAT, WRITE], servers=False, without_model=True)
    assert not build.result.success and build.asked == ["decompose_task"]
    assert "each of the steps 'add_vat', 'write_mail'" in build.result.error
    assert "there are no MCP tools" in build.result.error


@pytest.mark.parametrize("without_model", [True, False])
def test_a_plan_of_people_and_control_flow_only(without_model: bool) -> None:
    form = {"type": "object", "properties": {"amount": NUMBER}, "required": ["amount"]}
    build = Build(
        [],
        control_flow=[
            control("enter", "input"),
            control(
                "large", "condition", dependencies=["enter"], branches=[branch("true", "sign_off")]
            ),
            control("sign_off", "approval", dependencies=["enter"]),
        ],
        designed=[
            {"control_id": "enter", "form": form},
            {"control_id": "large", "expression": "enter.output.response.amount > 1000"},
        ],
        servers=False,
        without_model=without_model,
    )
    assert build.result.success, build.result.error
    assert build.result.output["validation"]["warnings"] == []
    assert build.asked == ["decompose_task", "design_contracts"]
    assert node_types(build.definition) == {
        "enter": "human",
        "large": "conditional",
        "sign_off": "human",
    }


def test_a_plan_without_any_step_fails() -> None:
    lacking = control("wait", "unsupported")
    build = Build([], control_flow=[lacking])
    assert not build.result.success and "no steps that a workflow can have" in build.result.error


def test_tool_steps_skip_the_work_per_step_without_the_option_too() -> None:
    build = Build([ADD_VAT, WRITE], {"add_vat": "basic-tools/calculate"})
    assert build.result.success, build.result.error
    assert node_types(build.definition) == {"add_vat": "tool", "write_mail": "task"}
    per_step = [node for node in build.asked if node in PER_STEP]
    assert sorted(per_step) == sorted(PER_STEP - {"tool_selector"})  # no model calls tools
    assert build.inputs["method_recommender"]["subtask_specification"]["subtask_id"] == "write_mail"
    assert "without_model" not in build.inputs["decompose_task"]
    prompt = by_id(build.definition)["write_mail"]["agent_component"]["system_prompt"]["inline"]
    assert "## Role" in prompt


def test_a_tool_that_does_not_fit_still_gives_a_task_with_a_prompt_and_a_warning() -> None:
    misfit = subtask("compute", {"formula": "workflow_input.formula"}, {}, final=True)
    build = Build([misfit], {"compute": "basic-tools/calculate"})
    assert build.result.success, build.result.error
    component = by_id(build.definition)["compute"]["agent_component"]
    assert "## Role" in component["system_prompt"]["inline"]
    assert component["model_requirements"]["selected_model"] == "gpt-4o"
    [warning] = build.result.output["validation"]["warnings"]
    assert "is done by a model: it has no parameters ['formula']" in warning


def test_a_required_argument_from_a_branch_needs_a_model() -> None:
    """The step before the loop decides as the assembler does: with the control flow."""
    load = reading(
        subtask("load", {}, {"results": {"type": "array"}}),
        expressions={"value": ["${workflow_input.a}"]},
    )
    extra = {**load, "subtask_id": "extra"}
    after = reading(
        subtask("after", {}, {}, final=True, dependencies=["check"]),
        expressions={"from": "extra.output.results"},
    )
    build = Build(
        [load, extra, after],
        dict.fromkeys(("load", "extra", "after"), "basic-tools/calculate"),
        [control("check", "condition", dependencies=["load"], branches=[branch("true", "extra")])],
        [{"control_id": "check", "expression": "workflow_input.more == true"}],
    )
    assert build.result.success, build.result.error
    assert node_types(build.definition)["after"] == "task"
    assert build.asked.count("model_recommender") == 1
    assert "always gives its parameters" in build.result.output["validation"]["warnings"][-1]


# ------------------------------------------------------------ a given plan

GIVEN = {"type": "dag", "subtasks": [{key: s[key] for key in PLANNED} for s in (ADD_VAT, WRITE)]}


def test_the_steps_of_a_given_plan_get_tools() -> None:
    before = json.dumps(GIVEN)
    plan = {**GIVEN, "subtasks": GIVEN["subtasks"][:1]}
    build = Build(
        [ADD_VAT],
        {"add_vat": "basic-tools/calculate"},
        execution_plan=plan,
        without_model=True,
    )
    assert build.result.success, build.result.error
    assert build.asked == ["assign_tools", "design_contracts"]
    assert build.inputs["assign_tools"]["steps"] == ["add_vat"]
    [designed] = build.inputs["design_contracts"]["execution_plan"]["subtasks"]
    assert designed == {**plan["subtasks"][0], "tool": "basic-tools/calculate"}
    assert node_types(build.definition) == {"add_vat": "tool"}
    assert json.dumps(GIVEN) == before


def test_the_reason_why_a_given_step_has_no_tool_is_reported() -> None:
    build = Build(
        [ADD_VAT, WRITE],
        {"add_vat": "basic-tools/calculate", "write_mail": "no available tool writes a text"},
        execution_plan=GIVEN,
        without_model=True,
    )
    assert not build.result.success
    assert build.result.output["validation"]["errors"] == [
        "Step 'write_mail' (Do the work of write_mail) needs a model: "
        "no available tool writes a text"
    ]


def test_a_given_plan_without_tools_fails_before_any_request() -> None:
    build = Build([ADD_VAT, WRITE], servers=False, execution_plan=GIVEN, without_model=True)
    assert not build.result.success and build.asked == []
    assert "there are no MCP tools" in build.result.error


def test_a_given_plan_gets_no_tools_without_the_option() -> None:
    build = Build([ADD_VAT, WRITE], execution_plan=GIVEN)
    assert build.result.success, build.result.error
    assert "assign_tools" not in build.asked
    assert set(node_types(build.definition).values()) == {"task"}


def test_given_tools_and_unknown_assignments_are_left_alone() -> None:
    first, second = GIVEN["subtasks"]
    plan = {"type": "dag", "subtasks": [{**first, "tool": "s/own"}, second]}
    assigned = [
        {"subtask_id": "add_vat", "tool": "s/other", "reason": "r"},
        {"subtask_id": "nobody", "tool": "s/other", "reason": "r"},
    ]
    context = FunctionContext("plan", available={"tools": [{"tool_id": "s/own"}]})
    chosen = choose_plan_function(
        {"given": plan, "assigned_tools": assigned, "without_model": True}, context
    )
    assert chosen["execution_plan"] == plan and chosen["no_tool"] == {}


def test_choose_plan_without_any_plan() -> None:
    with pytest.raises(FunctionError, match="no steps"):
        choose_plan_function({}, FunctionContext("plan"))


# ------------------------------------------------------------ people run it


def test_a_built_workflow_with_a_person_runs_without_a_model() -> None:
    build = Build(
        [{**ADD_VAT, "dependencies": ["sign_off"]}],
        {"add_vat": "basic-tools/calculate"},
        [control("sign_off", "approval")],
        without_model=True,
    )
    assert build.result.success, build.result.error
    build.definition["nodes"] = [n for n in build.definition["nodes"] if n["node_type"] == "human"]
    [person] = build.definition["nodes"]
    person["output_mapping"] = {"consumed_by": [], "is_workflow_output": True}
    build.definition["workflow_output"]["source_nodes"] = ["sign_off"]
    build.definition["workflow_output"]["schema"]["inline"] = {"type": "object"}
    run = Run(build.definition, {"amount": 5}, {}, decision="approve")
    assert run.result.success and run.ran == [], run.result.error


# ------------------------------------------------------------ Studio and API


class Studio:
    """A studio with the basic tools; the clarifier proposes the task in its first turn."""

    def __init__(self, path: Path):
        self.requests: List[Dict[str, Any]] = []
        nodes = get_workflow_builder_definition()["nodes"]
        clarify = json.loads((PREBUILT_WORKFLOWS_DIR / "clarify_task.json").read_text())
        steps = [{**ADD_VAT, "subtask_id": "add_the_vat"}]

        def respond(node_id: str, generated: Any) -> Any:
            if node_id == "clarifier":
                data = _request.get().rsplit("```json", 1)[1].split("```", 1)[0]
                self.requests.append(json.loads(data))
                history = [{"question": "Is this your task?", "answer": ""}]
                generated["task_specification"]["clarification_history"] = history
            elif node_id == "assign_tools":
                tool = "basic-tools/calculate"
                generated = {
                    "assignments": [
                        {"subtask_id": "add_the_vat", "reason": "A formula", "tool": tool}
                    ]
                }
            elif node_id == "decompose_task":
                planned = {key: steps[0][key] for key in PLANNED}
                generated["execution_plan"] = {
                    "type": "single_task",
                    "subtasks": [{**planned, "tool": "basic-tools/calculate"}],
                }
            elif node_id == "design_contracts":
                generated["enriched_subtasks"] = [
                    {**s, "orchestration_hints": HINTS} for s in steps
                ]
                generated["control_flow"] = []
            else:
                raise AssertionError(f"{node_id} asked the model")
            return generated

        self.app = create_app(
            path,
            llm_client=scripted_llm({"nodes": clarify["nodes"] + nodes}, respond),
            default_model="gpt-4o",
            mcp_servers={"basic-tools": build_server()},
        )


BPMN = process(element("task", "a", "Add the VAT"))


def _definition(run: Dict[str, Any]) -> Dict[str, Any]:
    assert run["status"] == "succeeded", run["error"]
    return run["build"]["workflow_definition"]  # type: ignore[no-any-return]


@pytest.fixture
def studio(tmp_path: Path) -> Studio:
    return Studio(tmp_path / "runs.json")


def test_a_conversation_knows_the_option_and_the_tools(studio: Studio) -> None:
    with TestClient(studio.app) as client:
        file = "prebuilt:clarify_and_build.json"
        started = _start(client, file, input={"without_model": True})
        run_id = started.json()["run_id"]
        _say(client, run_id, "answer", "Add 19% VAT")
        _say(client, run_id, "build")
        run = _built(client, run_id)
    assert node_types(_definition(run)) == {"add_the_vat": "tool"}
    [request] = studio.requests
    assert request["without_model"] is True
    assert "basic-tools/calculate" in {t["tool_id"] for t in request["available_tools"]}


@pytest.mark.parametrize("clarify", [False, True])
def test_a_bpmn_build_through_the_api(studio: Studio, clarify: bool) -> None:
    body = {"xml": BPMN, "without_model": True, "clarify": clarify}
    with TestClient(studio.app) as client:
        run_id = client.post("/api/bpmn/builds", json=body).json()["run_id"]
        if clarify:
            _say(client, run_id, "build")
        run = _built(client, run_id)
    assert node_types(_definition(run)) == {"add_the_vat": "tool"}


def test_a_build_through_the_api(studio: Studio) -> None:
    with TestClient(studio.app) as client:
        body = {"task": CLARIFIER_OUTPUT, "without_model": True}
        run = _built(client, client.post("/api/builds", json=body).json()["run_id"])
    assert node_types(_definition(run)) == {"add_the_vat": "tool"}


def test_a_process_that_only_people_do(tmp_path: Path) -> None:
    xml = process(element("user", "a", "Sign it"), element("user", "b", "File it"), flows("a > b"))
    with TestClient(create_app(tmp_path / "runs.json")) as client:
        body = {"xml": xml, "dry_run": True, "without_model": True}
        run = _built(client, client.post("/api/bpmn/builds", json=body).json()["run_id"])
    assert set(node_types(_definition(run)).values()) == {"human"}
