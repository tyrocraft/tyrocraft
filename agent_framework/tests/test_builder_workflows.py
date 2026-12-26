"""Existing workflows as steps of the workflows that the builder builds (#499)."""

import copy
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

pytest.importorskip("mcp")

from agent_framework.application import bpmn as bpmn_uc  # noqa: E402
from agent_framework.application import settings as settings_uc  # noqa: E402
from agent_framework.application import workflows as workflows_uc  # noqa: E402
from agent_framework.application.context import AppContext  # noqa: E402
from agent_framework.application.errors import Invalid  # noqa: E402
from agent_framework.basic_tools_server import build_server  # noqa: E402
from agent_framework.core import EscalationStore, WorkflowEngine, WorkflowError  # noqa: E402
from agent_framework.core.builder_workflows import (  # noqa: E402
    adopt_schemas,
    workflow_problems,
)
from agent_framework.core.functions import (  # noqa: E402
    FunctionContext,
    join_contracts_function,
    offered_workflows_function,
    relevant_workflows_function,
)
from agent_framework.core.nosql_engine import TinyDBEngine  # noqa: E402
from agent_framework.core.workflow_exceptions import WorkflowValidationError  # noqa: E402
from agent_framework.tests.test_bpmn import element, flows, process  # noqa: E402
from agent_framework.tests.test_build_without_model import (  # noqa: E402
    CLARIFIER_OUTPUT,
    PER_STEP,
    PLANNED,
    WRITE,
    Build,
    node_types,
)
from agent_framework.tests.test_control_flow import (  # noqa: E402
    NUMBER,
    STRING,
    branch,
    by_id,
    control,
    subtask,
)
from agent_framework.tests.test_resume_runs import _task  # noqa: E402
from agent_framework.tests.test_subworkflows import _call, _schema, _workflow  # noqa: E402

VAT: Dict[str, Any] = {"net": NUMBER, "note": STRING}
CONVERT = {
    "node_id": "convert",
    "node_type": "tool",
    "dependencies": [],
    "input_mapping": {
        "value": {"from": "workflow_input.net"},
        "from_unit": {"value": "km"},
        "to_unit": {"value": "m"},
    },
    "tool_config": {"server": "basic-tools", "tool": "convert_units"},
}
ASK = {
    "node_id": "ask",
    "node_type": "human",
    "dependencies": [],
    "input_mapping": {},
    "human_config": {
        "title": "Fine?",
        "actions": [{"id": "approve", "label": "Yes", "outcome": "continue"}],
    },
}
BOOK = {**CONVERT, "node_id": "book", "tool_config": {"server": "ledger", "tool": "book"}}


def child(workflow_id: str, *nodes: Dict[str, Any], **changes: Any) -> Dict[str, Any]:
    """A workflow that takes ``net`` (and a ``note``) and gives ``value``."""
    definition = _workflow(workflow_id, *(nodes or (CONVERT,)))
    definition["description"] = f"What {workflow_id} is for"
    definition["workflow_input"]["schema"] = _schema(
        {"type": "object", "required": ["net"], "properties": VAT}
    )
    definition["workflow_output"]["schema"] = _schema(
        {"type": "object", "required": ["value"], "properties": {"value": NUMBER, "unit": STRING}}
    )
    return {**definition, **changes}


def step(
    subtask_id: str = "convert_it",
    sources: Optional[Dict[str, str]] = None,
    output: Optional[Dict[str, Any]] = None,
    **options: Any,
) -> Dict[str, Any]:
    """A subtask whose contracts fit :func:`child`."""
    return subtask(
        subtask_id,
        {"net": "workflow_input.amount"} if sources is None else sources,
        {"value": NUMBER} if output is None else output,
        **{"final": True, **options},
    )


def options(tmp_path: Path, *children: Dict[str, Any], **more: Any) -> Dict[str, Any]:
    """Engine options that offer these workflows."""
    for definition in children:
        (tmp_path / f"{definition['workflow_id']}.json").write_text(json.dumps(definition))
    files = [f"{definition['workflow_id']}.json" for definition in children]
    return {"workflows_dir": tmp_path, "builder_workflows": files, **more}


def test_a_matching_step_becomes_a_workflow_node_that_runs(tmp_path: Path) -> None:
    engine = options(tmp_path, child("to_metres"))
    build = Build([step()], workflows={"convert_it": "to_metres.json"}, engine=engine)

    assert build.result.success, build.result.error
    # No prompt and no model for the step
    assert build.asked == ["recommend_workflows", "decompose_task", "design_contracts"]
    assert build.inputs["recommend_workflows"]["available_workflows"] == [
        {
            "workflow": "to_metres.json",
            "name": "To_metres",
            "description": "What to_metres is for",
            "input_fields": {"net": "number", "note": "string"},
            "output_fields": {"value": "number", "unit": "string"},
        }
    ]
    for planner in ("decompose_task", "design_contracts"):
        (relevant,) = build.inputs[planner]["available_workflows"]
        assert relevant["output_schema"]["required"] == ["value"]
    node = by_id(build.definition)["convert_it"]
    assert node["node_type"] == "workflow" and "agent_component" not in node
    assert node["workflow_config"] == build.engine.pin_workflow("to_metres.json")
    # The built workflow's own schemas are those of the workflow it runs
    assert build.definition["workflow_input"]["schema"]["inline"] == {
        "type": "object",
        "properties": {"amount": NUMBER},
        "required": ["amount"],
    }
    run = build.engine.execute(build.definition, {"amount": 2})
    assert run.success and run.output["value"] == 2000, run.error


def test_without_offered_workflows_nothing_is_asked(tmp_path: Path) -> None:
    build = Build([WRITE])
    assert build.result.success, build.result.error
    assert build.asked[:2] == ["decompose_task", "design_contracts"]
    for planner in ("decompose_task", "design_contracts"):
        assert "available_workflows" not in build.inputs[planner]


def test_none_may_fit(tmp_path: Path) -> None:
    build = Build([WRITE], engine=options(tmp_path, child("to_metres")))
    assert build.result.success, build.result.error
    assert build.asked[0] == "recommend_workflows"
    assert "available_workflows" not in build.inputs["decompose_task"]
    assert node_types(build.definition) == {"write_mail": "task"}


TWO_PROBLEMS = {"sources": {"amount": "workflow_input.amount"}, "output": {"total": NUMBER}}


def test_a_misfit_is_corrected_once(tmp_path: Path) -> None:
    engine = options(tmp_path, child("to_metres"))
    build = Build(
        [step(**TWO_PROBLEMS)],
        workflows={"convert_it": "to_metres.json"},
        corrected=[step()],
        engine=engine,
    )
    assert build.result.success, build.result.error
    assert build.asked == [
        "recommend_workflows",
        "decompose_task",
        "design_contracts",
        "correct_contracts",
    ]
    asked = build.inputs["correct_contracts"]
    problems = [p["problem"] for p in asked.pop("problems")]
    assert problems == [  # all of them, as there is one correction only
        "it has no input fields ['amount']",
        "nothing in the workflow always gives its input fields ['net']",
        "it doesn't declare the output field 'total'",
    ]
    del asked["previous_answer"]
    assert asked == build.inputs["design_contracts"]
    assert node_types(build.definition) == {"convert_it": "workflow"}
    assert build.result.output["validation"]["warnings"] == []


def test_a_correction_counts_for_its_batch_only() -> None:
    plan = {"type": "dag", "subtasks": [{"subtask_id": "a"}, {"subtask_id": "b"}]}

    def answer(step_id: str) -> Dict[str, Any]:
        report: Dict[str, Any] = {"warnings": []}
        steps = [subtask(step_id, {}, {})]
        return {"workflow_id": "w", "enriched_subtasks": steps, "validation_report": report}

    context = FunctionContext("contracts")
    joined: Dict[str, Any] = {}
    for step_id, problems in (("a", [{"problem": "x"}]), ("b", [])):
        latest = answer(step_id)
        latest["enriched_subtasks"][0]["description"] = "designed"
        joined = join_contracts_function(
            {
                "so_far": joined,
                "latest": latest,
                "corrected": answer("a"),  # a loop keeps it from the first batch
                "problems": problems,
                "batch": [step_id],
                "execution_plan": plan,
            },
            context,
        )
    described = {s["subtask_id"]: s["description"] for s in joined["enriched_subtasks"]}
    assert described == {"a": "Do the work of a", "b": "designed"}


def test_a_misfit_of_a_given_plan_fails_the_build(tmp_path: Path) -> None:
    plan = {
        "type": "single_task",
        "subtasks": [{**{k: step()[k] for k in PLANNED}, "workflow": "to_metres.json"}],
    }
    engine = options(tmp_path, child("to_metres"))
    build = Build([step(output={"total": NUMBER})], engine=engine, execution_plan=plan)
    assert not build.result.success
    assert build.asked.count("correct_contracts") == 1
    (error,) = build.result.output["validation"]["errors"]
    assert error.startswith("Step 'convert_it' can't run the workflow 'to_metres.json': ")
    assert error.endswith("A model can't stand in for it, as the given plan names it")


def test_a_misfit_becomes_a_model_step_with_a_warning(tmp_path: Path) -> None:
    misfit = step(output={"total": NUMBER})
    engine = options(tmp_path, child("to_metres"))
    build = Build([misfit], workflows={"convert_it": "to_metres.json"}, engine=engine)

    assert build.result.success, build.result.error
    assert PER_STEP - {"tool_selector"} <= set(build.asked)
    assert node_types(build.definition) == {"convert_it": "task"}
    (warning,) = build.result.output["validation"]["warnings"]
    assert "does not run the workflow 'to_metres.json' directly but is done by a model" in warning
    assert warning.endswith("it doesn't declare the output field 'total'")


@pytest.mark.parametrize(
    "inner, why", [(ASK, "asks a person"), (BOOK, "side-effecting tools ['ledger/book']")]
)
def test_a_misfit_that_no_model_can_replace_fails_the_build(
    tmp_path: Path, inner: Dict[str, Any], why: str
) -> None:
    # What the workflow runs counts too
    middle = child("middle", {**_call("inner.json"), "input_mapping": {}})
    engine = options(tmp_path, child("inner", inner), middle)
    build = Build(
        [step(output={"total": NUMBER})], workflows={"convert_it": "middle.json"}, engine=engine
    )

    assert not build.result.success
    (error,) = build.result.output["validation"]["errors"]
    assert error.startswith("Step 'convert_it' can't run the workflow 'middle.json': ")
    assert "A model can't stand in for it" in error and why in error


def test_a_fitting_workflow_that_asks_a_person_is_not_retried(tmp_path: Path) -> None:
    engine = options(tmp_path, child("asking", ASK))
    build = Build([step()], workflows={"convert_it": "asking.json"}, engine=engine)
    assert build.result.success, build.result.error
    assert by_id(build.definition)["convert_it"]["error_handling"] == {"strategy": "fail"}


def test_side_effects_need_approval_and_a_condition_that_can_be_built(tmp_path: Path) -> None:
    engine = options(tmp_path, child("booking", BOOK))
    run_it = {"workflows": {"convert_it": "booking.json"}}
    build = Build([step()], engine=engine, **run_it)
    assert "uses side-effecting tools ['ledger/book']" in str(build.result.error)

    engine["escalations"] = EscalationStore(TinyDBEngine(":memory:"))
    assert Build([step()], engine=engine, **run_it).result.success
    build = Build(
        [step()],
        control_flow=[control("large", "condition", branches=[branch("true", "convert_it")])],
        designed=[
            {"control_id": "large", "expression": "workflow_input.a > 1 and workflow_input.b > 1"}
        ],
        engine=engine,
        **run_it,
    )
    assert "would run every time" in str(build.result.error)


def test_a_workflow_must_not_run_the_new_one(tmp_path: Path) -> None:
    name = CLARIFIER_OUTPUT["task_specification"]["task_name"]
    own_id = name.lower().replace(" ", "_")
    outer = child("outer", {**_call(f"{own_id}.json"), "input_mapping": {}})
    engine = options(tmp_path, child(own_id), outer)
    build = Build([step()], workflows={"convert_it": "outer.json"}, engine=engine)
    assert not build.result.success
    assert "a workflow must not call itself" in str(build.result.error)


def test_without_a_model_only_such_workflows_are_offered(tmp_path: Path) -> None:
    engine = options(tmp_path, child("to_metres"), child("thinks", _task("think")))
    planned = {"workflows": {"convert_it": "to_metres.json"}, "without_model": True}
    build = Build([step()], servers=True, engine=engine, **planned)
    assert build.result.success, build.result.error
    offered = build.inputs["recommend_workflows"]["available_workflows"]
    assert [w["workflow"] for w in offered] == ["to_metres.json"]

    # A given plan may name another one
    plan = {
        "type": "single_task",
        "subtasks": [{**{k: step()[k] for k in PLANNED}, "workflow": "thinks.json"}],
    }
    build = Build([step()], engine=engine, without_model=True, execution_plan=plan)
    assert build.asked == ["design_contracts"]  # nor does it need a tool
    (error,) = build.result.output["validation"]["errors"]
    assert error == "Step 'convert_it' runs the workflow 'thinks.json', which needs a model"


def test_a_given_plan_names_its_workflows(tmp_path: Path) -> None:
    plan = {
        "type": "single_task",
        "subtasks": [{**{k: step()[k] for k in PLANNED}, "workflow": "to_metres.json"}],
    }
    engine = options(tmp_path, child("to_metres"), child("other"))
    build = Build([step()], engine=engine, execution_plan=plan)
    assert build.result.success, build.result.error
    assert build.asked == ["design_contracts"]
    (relevant,) = build.inputs["design_contracts"]["available_workflows"]
    assert relevant["workflow"] == "to_metres.json"
    assert node_types(build.definition) == {"convert_it": "workflow"}


# ------------------------------------------------------------------ what can be offered


def _engine(**more: Any) -> WorkflowEngine:
    return WorkflowEngine(mcp_servers={"basic-tools": build_server()}, **more)


def test_the_records_say_what_a_workflow_does(tmp_path: Path) -> None:
    outer = child("outer", {**_call("inner.json"), "input_mapping": {}}, _task("think"), ASK)
    engine = _engine(**options(tmp_path, child("inner", CONVERT, BOOK), outer))
    inner, outer = engine._discover_workflows()
    assert (inner["needs_model"], inner["asks_people"]) == (False, False)
    # The converter is known to have none; a tool that nobody lists may have some
    assert inner["side_effects"] == outer["side_effects"] == ["ledger/book"]
    assert (outer["needs_model"], outer["asks_people"]) == (True, True)
    assert outer["calls"] == ["inner", "outer"]


def test_what_cannot_be_offered_fails_the_build_with_the_reason(tmp_path: Path) -> None:
    vague = child("vague")
    vague["workflow_output"]["schema"] = _schema({"type": "object"})
    broken = child("broken", {**CONVERT, "dependencies": ["gone"]})
    engine = _engine(**options(tmp_path, child("fine"), vague, broken))
    assert engine.offer_problem("fine.json") is None
    assert "its output schema declares no fields" in str(engine.offer_problem("vague.json"))
    assert "it is invalid: " in str(engine.offer_problem("broken.json"))
    assert "no such workflow" in str(engine.offer_problem("gone.json"))
    with pytest.raises(WorkflowError, match="'vague.json' can't be offered"):
        engine._discover_workflows()


def test_too_many_workflows(tmp_path: Path) -> None:
    offer = options(tmp_path, child("one"), child("two"))
    assert len(_engine(**offer, max_builder_workflows=2)._discover_workflows()) == 2
    with pytest.raises(WorkflowError, match="2 workflows are offered.*at most 1"):
        _engine(**offer, max_builder_workflows=1)._discover_workflows()


def test_a_build_without_a_client_says_so_first(tmp_path: Path) -> None:
    with pytest.raises(WorkflowValidationError):
        _engine(builder_workflows=["gone.json"]).build(CLARIFIER_OUTPUT)


# ------------------------------------------------------------------ contracts


@pytest.fixture
def record(tmp_path: Path) -> Dict[str, Any]:
    items = {"type": "array", "items": {"type": "object", "required": ["id"]}}
    items["items"]["properties"] = {"id": {"type": "integer"}}  # type: ignore[index]
    definition = child("listed")
    definition["workflow_input"]["schema"]["inline"]["properties"] = {**VAT, "items": items}
    definition["workflow_output"]["schema"]["inline"]["properties"]["items"] = items
    return _engine(**options(tmp_path, definition))._discover_workflows()[0]


def _items(**fields: Any) -> Dict[str, Any]:
    return {"type": "array", "items": {"type": "object", "properties": fields}}


@pytest.mark.parametrize(
    "misfit, reason",
    [
        (step(sources={"net": "workflow_input.a", "tax": "workflow_input.b"}), "['tax']"),
        (step(sources={}), "always gives its input fields ['net']"),
        (step(inputs={"net": STRING}), "'net' is string, not number"),
        (step(output={"unit": STRING}), "may lack the field 'unit'"),
        (step(output={"value": STRING}), "'value' is number, not string"),
        (
            step(
                sources={"net": "workflow_input.a", "items": "workflow_input.b"},
                inputs={"items": _items(name=STRING)},
            ),
            "'items[]' has no field 'id'",
        ),
    ],
)
def test_contracts_that_do_not_fit(
    record: Dict[str, Any], misfit: Dict[str, Any], reason: str
) -> None:
    assert reason in "; ".join(workflow_problems(misfit, record))


def test_contracts_that_fit(record: Dict[str, Any]) -> None:
    fits = step(
        sources={"net": "workflow_input.a", "items": "workflow_input.b"},
        inputs={"net": {"type": "integer"}, "items": {"type": "array"}},
    )
    optional = copy.deepcopy(fits)
    optional["output_contract"]["schema"]["properties"]["items"] = _items(id=NUMBER)
    assert not list(workflow_problems(fits, record))
    assert not list(workflow_problems(optional, record))
    assert "not available" in "; ".join(workflow_problems(fits, None))

    adopt_schemas(fits, record)
    assert fits["input_contract"]["schema"]["properties"]["net"] == NUMBER
    assert fits["input_contract"]["schema"]["required"] == ["net"]
    assert fits["output_contract"]["schema"] == record["output_schema"]
    assert fits["output_contract"]["is_final_output"] is True


def test_the_functions_without_workflows() -> None:
    context = FunctionContext("n")
    assert offered_workflows_function({}, context) == {"workflows": []}
    assert relevant_workflows_function({"recommended": [{"workflow": "x"}]}, context) == {}


# ------------------------------------------------------------------ project settings


def _project(tmp_path: Path, **settings: Any) -> AppContext:
    (tmp_path / "workflows").mkdir()
    options(tmp_path / "workflows", child("to_metres"))
    path = tmp_path / "studio.json"
    path.write_text(json.dumps({"store": "s.json", "workflows": "workflows", **settings}))
    return AppContext.from_settings(settings_path=path)


def test_the_project_setting(tmp_path: Path) -> None:
    context = _project(tmp_path, builder_workflows=["to_metres.json", "gone.json"])
    listed = {w.file: w for w in settings_uc.list_builder_workflows(context).workflows}
    offered: List[str] = [file for file, w in listed.items() if w.offered]
    assert offered == ["to_metres.json", "gone.json"]
    assert listed["to_metres.json"].problem is None
    assert "no such workflow" in str(listed["gone.json"].problem)
    assert "prebuilt:clarify_task.json" in listed


@pytest.mark.parametrize(
    "changes, field",
    [
        ({"builder_workflows": "x.json"}, "builder_workflows"),
        ({"builder_workflows": ["a.json", "b.json"], "max_builder_workflows": 1}, None),
        ({"max_builder_workflows": 0}, "max_builder_workflows"),
    ],
)
def test_settings_that_cannot_be_used(
    tmp_path: Path, changes: Dict[str, Any], field: Optional[str]
) -> None:
    context = _project(tmp_path)
    with pytest.raises(Invalid) as error:
        settings_uc.save_settings(context, {**context.settings.to_dict(), **changes})
    assert list(error.value.errors) == [field or "builder_workflows"]


# ------------------------------------------------------------------ BPMN call activities


def _calls(*called: str) -> str:
    """A process that calls these processes one after the other, then does a task."""
    ids = [f"c{i}" for i in range(len(called))]
    return process(
        element("start", "s"),
        element("end", "e"),
        *[
            element("callActivity", i, f"Call {i}", more=f'calledElement="{c}"' if c else "")
            for i, c in zip(ids, called, strict=True)
        ],
        element("task", "t", "Write a report"),
        flows(" > ".join(["s", *ids, "t", "e"])),
    )


def _calling_project(tmp_path: Path) -> AppContext:
    context = _project(tmp_path, builder_workflows=["to_metres.json", "twin_1.json", "twin_2.json"])
    folder = tmp_path / "workflows"
    options(folder, child("switched_off"))
    for name in ("twin_1", "twin_2"):
        (folder / f"{name}.json").write_text(json.dumps(child("twin")))
    return context


def test_calls_find_their_workflow_by_its_id(tmp_path: Path) -> None:
    context = _calling_project(tmp_path)
    content = bpmn_uc.read_bpmn(context, _calls("to_metres", "switched_off", "twin", "gone", ""))
    assert [c.workflow for c in content.calls] == ["to_metres.json", None, None, None, None]
    found, off, twins, gone, unnamed = [c.problem or "" for c in content.calls]
    assert found == ""
    assert "'switched_off.json' has this ID, but it is not offered as a step" in off
    assert twins == "Several workflows have the ID 'twin': twin_1.json, twin_2.json"
    assert gone == "No workflow has the ID 'gone'"
    assert unnamed == "The file doesn't say which process it calls"
    assert [(s.id, s.type) for s in content.steps] == [
        ("call_c0", "workflow"),
        ("write_a_report", "task"),
    ]
    assert len(content.unsupported) == 4
    assert [w.file for w in content.workflows] == ["to_metres.json", "twin_1.json", "twin_2.json"]


def test_a_workflow_can_be_chosen_for_a_call(tmp_path: Path) -> None:
    context, xml = _calling_project(tmp_path), _calls("to_metres", "twin")
    content = bpmn_uc.read_bpmn(context, xml, {"c0": None, "c1": "twin_2.json"})
    assert [(c.workflow, c.problem) for c in content.calls] == [(None, None), ("twin_2.json", None)]
    assert len(content.unsupported) == 1
    with pytest.raises(Invalid, match="not one of the workflows offered"):
        bpmn_uc.read_bpmn(context, xml, {"c0": "switched_off.json"})
    with pytest.raises(Invalid, match="no call activity with the ID c9"):
        bpmn_uc.read_bpmn(context, xml, {"c9": "to_metres.json"})
    with pytest.raises(Invalid) as refused:
        bpmn_uc.build_bpmn(context, xml)
    assert "Several workflows have the ID 'twin'" in str(refused.value.errors)
    only = process(element("start", "s"), element("callActivity", "c", "Call"), flows("s > c"))
    assert bpmn_uc.read_bpmn(context, only).steps == []
    with pytest.raises(Invalid, match="no task that can be converted"):
        bpmn_uc.build_bpmn(context, only, leave_out=True)


def test_an_exported_file_keeps_its_calls_when_it_is_changed(tmp_path: Path) -> None:
    context = _calling_project(tmp_path)
    parent = _workflow(
        "parent",
        {**_call("to_metres.json"), "name": "Convert it"},
        {**_call("gone.json", "lost", ["call"]), "name": "Call the lost one"},
    )
    (tmp_path / "workflows" / "parent.json").write_text(json.dumps(parent))
    xml = workflows_uc.export_workflow(context, "parent.json", "bpmn").content
    assert xml.count("calledElement") == 1  # a workflow that can't be loaded has no ID
    assert bpmn_uc.read_bpmn(context, xml).workflow is not None

    changed = xml.replace('sourceRef="call" targetRef="lost"', 'sourceRef="Start" targetRef="lost"')
    assert changed != xml
    content = bpmn_uc.read_bpmn(context, changed)
    assert content.workflow is None
    assert [(c.id, c.workflow) for c in content.calls] == [
        ("call", "to_metres.json"),
        ("lost", None),
    ]


def test_a_process_with_a_call_builds_a_workflow_that_runs_it(tmp_path: Path) -> None:
    (tmp_path / "project").mkdir()
    context = _calling_project(tmp_path / "project")
    call = element("callActivity", "c", "Convert it", more='calledElement="to_metres"')
    xml = process(element("start", "s"), call, element("end", "e"), flows("s > c > e"))
    plan = bpmn_uc.read_bpmn(context, xml).execution_plan
    build = Build([step()], engine=options(tmp_path, child("to_metres")), execution_plan=plan)
    assert build.result.success, build.result.error
    assert build.asked == ["design_contracts"]
    run = build.engine.execute(build.definition, {"amount": 2})
    assert run.success and run.output["value"] == 2000, run.error
