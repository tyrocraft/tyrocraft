"""Data contracts of large plans, designed in batches (#504)."""

import json
from typing import Any, Dict, List

import pytest

from agent_framework.core import WorkflowEngine, get_workflow_builder_definition
from agent_framework.core.contract_batches import MAX_BATCH, join_contracts, plan_batches
from agent_framework.tests import test_workflow_build
from agent_framework.tests.test_control_flow import by_id, subtask
from agent_framework.tests.test_workflow_build import CLARIFIER_OUTPUT, MODELS, scripted_llm

NUMBER = {"type": "number"}


def steps(count: int) -> List[Dict[str, Any]]:
    """A chain of subtasks step_1, step_2, ..."""
    return [
        {
            "subtask_id": f"step_{i}",
            "description": f"Do step number {i}",
            "operation_type": "transformation",
            "estimated_complexity": "simple",
            "dependencies": [f"step_{i - 1}"] if i > 1 else [],
        }
        for i in range(1, count + 1)
    ]


def control(control_id: str, kind: str, dependencies: List[str], **more: Any) -> Dict[str, Any]:
    description = f"The {kind} step"
    return {
        "control_id": control_id,
        "type": kind,
        "description": description,
        "dependencies": dependencies,
        **more,
    }


def batches_of(plan: Dict[str, Any]) -> List[List[str]]:
    return [batch["steps"] for batch in plan_batches(plan)]


def test_a_plan_that_fits_one_call_is_not_split() -> None:
    assert plan_batches({"subtasks": steps(MAX_BATCH)}) == [{}]
    # Control flow without a contract or a form doesn't count, a form does
    gate = control(
        "gate", "condition", ["step_1"], branches=[{"when": "true", "steps": ["step_2"]}]
    )
    assert plan_batches({"subtasks": steps(MAX_BATCH), "control_flow": [gate]}) == [{}]
    form = control("form", "input", ["step_1"])
    assert len(batches_of({"subtasks": steps(MAX_BATCH), "control_flow": [form]})) == 2


def test_batches_are_even_and_follow_the_dependencies() -> None:
    plan = {"subtasks": steps(21)[::-1]}
    batches = batches_of(plan)
    assert [len(batch) for batch in batches] == [7, 7, 7]
    assert sum(batches, []) == [f"step_{i}" for i in range(1, 22)]


def test_a_gateway_stays_with_the_step_it_reads_and_before_its_branches() -> None:
    subtasks = steps(12)
    for step in subtasks[6:]:
        step["dependencies"] = ["gate"]
    subtasks[6]["dependencies"] = []
    gate = control(
        "gate", "condition", ["step_6"], branches=[{"when": "true", "steps": ["step_7"]}]
    )
    first, second = batches_of({"subtasks": subtasks, "control_flow": [gate]})
    assert first == [f"step_{i}" for i in range(1, 7)] + ["gate"]
    assert second[0] == "step_7"  # what waits for the gateway waits for its branches


def test_a_plan_with_a_cycle_keeps_all_steps() -> None:
    subtasks = steps(11)
    subtasks[0]["dependencies"] = ["step_11"]
    assert sorted(sum(batches_of({"subtasks": subtasks}), [])) == sorted(
        s["subtask_id"] for s in subtasks
    )


def answer(*enriched: Dict[str, Any], **more: Any) -> Dict[str, Any]:
    report = {"all_inputs_satisfied": True, "warnings": []}
    return {
        "workflow_id": "w",
        "enriched_subtasks": list(enriched),
        "validation_report": report,
        **more,
    }


def test_a_field_that_a_later_batch_reads_is_declared_where_it_comes_from() -> None:
    plan = {"subtasks": steps(3)}
    form = {"type": "object", "properties": {"note": {"type": "string"}}}
    known = join_contracts(
        None,
        answer(
            subtask("step_1", {"text": "workflow_input.text"}, {"a": NUMBER}),
            subtask("other", {}, {"a": NUMBER}),
            control_flow=[{"control_id": "ask", "form": form}],
        ),
        ["step_1", "ask"],
        plan,
    )
    assert list(known["known"]["outputs"]) == ["step_1"]  # only the batch's own steps
    assert list(known["known"]["workflow_input"]) == ["text"]
    before = json.dumps(known)
    reads = {"b": "step_1.output.b", "a": "step_1.output.a", "city": "ask.output.response.city"}
    joined = join_contracts(
        known, answer(subtask("step_2", reads, {"c": NUMBER})), ["step_2"], plan
    )
    assert json.dumps(known) == before
    first = joined["enriched_subtasks"][0]["output_contract"]["schema"]
    assert list(first["properties"]) == ["a", "b"] and "b" in first["required"]
    assert list(joined["control_flow"][0]["form"]["properties"]) == ["note", "city"]


def test_a_batch_without_all_its_subtasks_fails() -> None:
    with pytest.raises(ValueError, match="for step_2"):
        join_contracts(
            None,
            answer(subtask("step_1", {}, {"a": NUMBER})),
            ["step_1", "step_2"],
            {"subtasks": steps(2)},
        )


def test_a_large_plan_builds_a_valid_workflow() -> None:
    requests: List[Dict[str, Any]] = []
    respond = test_workflow_build.builder_responder(["RICE", "RICE"])
    plan = {"type": "dag", "subtasks": steps(25)}

    def answers(node_id: str, generated: Any) -> Any:
        if node_id == "method_recommender":
            generated["recommendation"]["primary_method"] = "RICE"
            return generated
        result = respond(node_id, generated)
        if node_id == "design_contracts":
            request = test_workflow_build._request.get()
            data = json.loads(request.rsplit("## Input Data\n\n```json", 1)[1].split("```", 1)[0])
            requests.append(data)
            template = result["enriched_subtasks"][0]
            result["enriched_subtasks"] = []
            for step in data["batch"]:
                number = int(step.removeprefix("step_"))
                source = f"step_{number - 1}.output.value" if number > 1 else "workflow_input.value"
                last = number == 25
                enriched = subtask(step, {"value": source}, {"value": NUMBER}, last)
                more = {k: v for k, v in template.items() if k not in enriched}
                enriched.update(more, dependencies=[f"step_{number - 1}"] if number > 1 else [])
                result["enriched_subtasks"].append(enriched)
        return result

    client = scripted_llm(get_workflow_builder_definition(), answers)
    result = WorkflowEngine(default_model="gpt-4", llm_client=client).build(
        CLARIFIER_OUTPUT, available_models=MODELS, execution_plan=plan
    )
    assert result.success, result.error
    assert [len(r["batch"]) for r in requests] == [9, 9, 7]
    assert "earlier_contracts" not in requests[0]
    assert len(requests[2]["earlier_contracts"]["outputs"]) == 18
    assert list(requests[2]["earlier_contracts"]["workflow_input"]) == ["value"]
    definition = result.output["workflow_definition"]
    assert result.output["validation"] == {"is_valid": True, "errors": [], "warnings": []}
    nodes = by_id(definition)
    assert len(nodes) == 25 and nodes["step_10"]["dependencies"] == ["step_9"]
