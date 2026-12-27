"""Control flow in built workflows (#496): the assembler's conditional, switch, human and
loop nodes, that they run as planned, and what is reported when one can't be built."""

import copy
import json
import threading
import time
from typing import Any, Dict, List, Optional
from unittest.mock import Mock

import pytest
from openai import OpenAI

from tyrocraft.core import (
    SchemaLoader,
    WorkflowEngine,
    WorkflowExecutionResult,
    get_workflow_builder_definition,
)
from tyrocraft.core.control_flow import CONTROL_FLOW_TYPES
from tyrocraft.core.escalations import EscalationStore
from tyrocraft.core.nosql_engine import TinyDBEngine
from tyrocraft.core.prompt_loader import PromptLoader
from tyrocraft.core.rejection_reasons import DEFAULT_REASONS
from tyrocraft.core.workflow_assembly import WorkflowAssemblyError, assemble_workflow
from tyrocraft.core.workflow_validator import WorkflowValidator
from tyrocraft.tests.records import plain
from tyrocraft.tests.test_workflow_build import (
    CLARIFIER_OUTPUT,
    MODELS,
    builder_responder,
    scripted_llm,
)

STRING = {"type": "string"}
NUMBER = {"type": "number"}
LIST = {"type": "array", "items": STRING}
INVOICE = {"type": "object", "properties": {"amount": NUMBER, "vendor": STRING}}


def subtask(
    subtask_id: str,
    sources: Dict[str, str],
    output: Dict[str, Any],
    final: bool = False,
    dependencies: Optional[List[str]] = None,
    inputs: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """An enriched subtask with the given sources and output properties."""
    return {
        "subtask_id": subtask_id,
        "description": f"Do the work of {subtask_id}",
        "operation_type": "analysis",
        "estimated_complexity": "moderate",
        "dependencies": dependencies or [],
        "input_contract": {
            "sources": {f: {"from": path, "description": f} for f, path in sources.items()},
            "schema": {
                "type": "object",
                "required": list(sources),
                "properties": {f: (inputs or {}).get(f, {}) for f in sources},
            },
        },
        "output_contract": {
            "schema": {"type": "object", "required": list(output), "properties": output},
            "consumed_by": [],
            "is_final_output": final,
        },
    }


def control(control_id: str, kind: str, **settings: Any) -> Dict[str, Any]:
    return {
        "control_id": control_id,
        "type": kind,
        "description": f"What {control_id} is for",
        **settings,
    }


def branch(when: str, *steps: str) -> Dict[str, Any]:
    return {"when": when, "steps": list(steps)}


def assemble(
    subtasks: List[Dict[str, Any]],
    control_flow: List[Dict[str, Any]],
    expressions: Dict[str, str],
    warnings: Optional[List[str]] = None,
    forms: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """The assembled definition, which must be valid; the prompts are the subtask IDs."""
    results = [
        {
            "route_to_prompt_builder": {
                "branch_output": {
                    "prompt": {"system_message": f"<{s['subtask_id']}> " + "." * 60},
                    "orchestration": {"model_requirements": {"reasoning_depth": "basic"}},
                }
            }
        }
        for s in subtasks
    ]
    found: List[str] = []
    definition = assemble_workflow(
        CLARIFIER_OUTPUT,
        {
            "decomposition": {
                "execution_plan": {"type": "dag", "subtasks": [], "control_flow": control_flow}
            },
            "contracts": {
                "enriched_subtasks": subtasks,
                "control_flow": [
                    {"control_id": key, "expression": value} for key, value in expressions.items()
                ]
                + [{"control_id": key, "form": form} for key, form in (forms or {}).items()],
            },
            "subtask_results": {"results": results},
        },
        warnings=found,
    )
    assert WorkflowValidator(SchemaLoader()).validate(definition) == (True, [])
    if warnings is None:
        assert found == []
    else:
        warnings.extend(found)
    return definition


def by_id(definition: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {node["node_id"]: node for node in definition["nodes"]}


class Run:
    """Runs a definition; ``answers`` gives each task's output, or a function of its input."""

    def __init__(
        self,
        definition: Dict[str, Any],
        workflow_input: Dict[str, Any],
        answers: Dict[str, Any],
        decision: Optional[str] = None,
        response: Optional[Dict[str, Any]] = None,
    ):
        self.ran: List[str] = []
        self.inputs: List[Dict[str, Any]] = []
        self.asked: List[Dict[str, Any]] = []

        def create(**kwargs: Any) -> Mock:
            content = "\n".join(m["content"] for m in kwargs["messages"])
            task = next(name for name in answers if f"<{name}>" in content)
            given = json.loads(content.rsplit("```json", 1)[1].split("```", 1)[0])
            self.ran.append(task)
            self.inputs.append(given)
            answer = answers[task]
            response = Mock()
            response.choices = [Mock()]
            response.choices[0].message.content = json.dumps(
                answer(given) if callable(answer) else answer
            )
            response.usage = Mock(total_tokens=1)
            return response

        client = Mock(spec=OpenAI)
        client.chat.completions.create.side_effect = create
        escalations = EscalationStore(TinyDBEngine(":memory:"), poll_seconds=0.01)
        engine = WorkflowEngine(default_model="gpt-4", llm_client=client, escalations=escalations)
        results: List[WorkflowExecutionResult] = []
        thread = threading.Thread(
            target=lambda: results.append(engine.execute(definition, workflow_input)), daemon=True
        )
        thread.start()
        deadline = time.monotonic() + 20
        while thread.is_alive() and time.monotonic() < deadline:
            for escalation in escalations.query(status="open"):
                self.asked.append(plain(escalation))
                assert decision, "nobody should be asked"
                escalations.resolve(escalation.escalation_id, decision, response, responder="kim")
            time.sleep(0.01)
        assert results, "the run didn't finish"
        self.result = results[0]


# ------------------------------------------------------------ conditions and approvals

EXTRACT = subtask("extract", {"text": "workflow_input.text"}, {"amount": NUMBER})
BOOK = subtask(
    "book", {"amount": "extract.output.amount"}, {"id": STRING}, True, ["extract", "check"]
)
APPROVAL_PLAN = [
    control("check", "condition", dependencies=["extract"], branches=[branch("true", "approve")]),
    control("approve", "approval", dependencies=["extract"]),
]
OVER_1000 = {"check": "extract.output.amount > 1000"}


def approval_workflow() -> Dict[str, Any]:
    """The issue's example: if the amount is over 1,000, ask a manager."""
    return assemble([EXTRACT, BOOK], APPROVAL_PLAN, OVER_1000)


def run_approval(amount: int, decision: Optional[str] = None, response: Any = None) -> Run:
    answers = {"extract": {"amount": amount}, "book": {"id": "B1"}}
    return Run(approval_workflow(), {"text": "x"}, answers, decision, response)


def test_condition_with_an_approval_builds_the_nodes() -> None:
    nodes = by_id(approval_workflow())
    assert {i: n["node_type"] for i, n in nodes.items()} == {
        "extract": "task",
        "book": "task",
        "check": "conditional",
        "approve": "human",
    }
    assert nodes["check"]["conditional_config"] == {
        "condition": "extract.output.amount > 1000",
        "if_true": "approve",
    }
    assert nodes["check"]["dependencies"] == ["extract"]
    assert nodes["book"]["dependencies"] == ["extract", "check"]
    assert nodes["approve"]["input_mapping"] == {"extract": {"from": "extract.output"}}


def test_a_small_amount_asks_nobody() -> None:
    run = run_approval(10)
    assert run.result.success, run.result.error
    assert run.result.output == {"id": "B1"}


def test_an_approval_pauses_the_run_and_shows_the_context() -> None:
    run = run_approval(5000, "approve")
    assert run.result.success, run.result.error
    assert [asked["context"] for asked in run.asked] == [{"extract": {"amount": 5000}}]
    assert run.ran == ["extract", "book"]


def test_a_rejection_stops_the_run() -> None:
    run = run_approval(5000, "reject", {"reason": "Not allowed"})
    assert not run.result.success
    assert run.ran == ["extract"]
    assert len(run.asked) == 1


@pytest.mark.parametrize(
    "planned, offered",
    [
        ({}, [*DEFAULT_REASONS, "Other"]),
        ({"reasons": []}, [*DEFAULT_REASONS, "Other"]),
        ({"reasons": ["Too late", "Other", "Too late"]}, ["Too late", "Other"]),
    ],
)
def test_a_rejection_takes_a_reason_from_a_list(planned: Any, offered: List[str]) -> None:
    plan = [APPROVAL_PLAN[0], {**APPROVAL_PLAN[1], **planned}]
    nodes = by_id(assemble([EXTRACT, BOOK], plan, OVER_1000))
    approve, reject = nodes["approve"]["human_config"]["actions"]
    assert "response_schema" not in approve
    form = reject["response_schema"]["inline"]
    assert form["properties"]["reason"]["enum"] == offered
    assert form["required"] == ["reason"]


def test_a_rejection_that_a_condition_reads_is_handled() -> None:
    definition = assemble(
        [
            EXTRACT,
            subtask("pay", {"amount": "extract.output.amount"}, {"id": STRING}, True, ["decide"]),
            subtask("refuse", {"amount": "extract.output.amount"}, {"why": STRING}, True),
        ],
        [
            control("approve", "approval", dependencies=["extract"]),
            control(
                "decide", "switch", branches=[branch("approve", "pay"), branch("reject", "refuse")]
            ),
        ],
        {"decide": "approve.output.action"},
    )
    answers = {"extract": {"amount": 1}, "pay": {"id": "P"}, "refuse": {"why": "no"}}
    run = Run(definition, {"text": "x"}, answers, "reject", {"reason": "Not allowed"})
    assert run.result.success, run.result.error
    # Only the branch that ran is in the output, under its node ID
    assert run.result.output == {"refuse": {"why": "no"}}
    schema = definition["workflow_output"]["schema"]["inline"]
    assert set(schema["properties"]) == {"pay", "refuse"} and schema["required"] == []


def test_an_approval_without_dependencies_shows_the_workflow_input() -> None:
    definition = assemble(
        [subtask("send", {"text": "workflow_input.text"}, {"id": STRING}, True, ["approve"])],
        [control("approve", "approval")],
        {},
    )
    run = Run(definition, {"text": "hi"}, {"send": {"id": "1"}}, "approve")
    assert run.result.success, run.result.error
    assert run.asked[0]["context"] == {"request": {"text": "hi"}}


# ------------------------------------------------------------ forms

ADDRESS = {"type": "object", "required": ["city"], "properties": {"city": STRING, "floor": NUMBER}}


def form_workflow(forms: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    sources = {"text": "workflow_input.text", "city": "enter.output.response.city"}
    ship = subtask("ship", sources, {"id": STRING}, True, ["enter"], {"city": STRING})
    return assemble(
        [EXTRACT, ship], [control("enter", "input", dependencies=["extract"])], {}, None, forms
    )


def test_a_person_fills_in_a_form_that_later_steps_read() -> None:
    definition = form_workflow({"enter": ADDRESS})
    action = by_id(definition)["enter"]["human_config"]["actions"]
    assert [(a["id"], a["outcome"]) for a in action] == [("send", "continue")]
    assert action[0]["response_schema"]["inline"] == ADDRESS
    answers = {"extract": {"amount": 1}, "ship": {"id": "S1"}}
    run = Run(definition, {"text": "x"}, answers, "send", {"city": "Bern"})
    assert run.result.success, run.result.error
    assert run.asked[0]["context"] == {"extract": {"amount": 1}}
    assert run.inputs[-1] == {"text": "x", "city": "Bern"}


def test_a_field_that_a_step_reads_is_added_to_the_form() -> None:
    action = by_id(form_workflow(None))["enter"]["human_config"]["actions"][0]
    form = {"type": "object", "required": ["city"], "properties": {"city": STRING}}
    assert action["response_schema"]["inline"] == form


def test_without_a_form_the_person_only_confirms() -> None:
    definition = assemble(
        [subtask("send", {"text": "workflow_input.text"}, {"id": STRING}, True, ["call"])],
        [control("call", "input")],
        {},
    )
    run = Run(definition, {"text": "hi"}, {"send": {"id": "1"}}, "done")
    assert run.result.success, run.result.error


def test_a_condition_makes_the_form_field_it_reads_required() -> None:
    definition = assemble(
        [EXTRACT, BOOK],
        [
            control("enter", "input", dependencies=["extract"]),
            control("check", "condition", branches=[branch("true", "book")]),
        ],
        {"check": "enter.output.response.floor > 3"},
        None,
        {"enter": ADDRESS},
    )
    nodes = by_id(definition)
    assert nodes["check"]["dependencies"] == ["extract", "enter"]
    form = nodes["enter"]["human_config"]["actions"][0]["response_schema"]["inline"]
    assert form["required"] == ["city", "floor"]


def test_a_form_in_a_loop_is_asked_per_item() -> None:
    definition = assemble(
        [
            subtask("read", {"all": "workflow_input.names"}, {"names": LIST}, inputs={"all": LIST}),
            subtask("report", {"entries": "each.output.results"}, {"text": STRING}, True, ["each"]),
        ],
        [control("each", "for_each", steps=["enter"]), control("enter", "input")],
        {"each": "read.output.names"},
        None,
        {"enter": ADDRESS},
    )
    answers = {"read": {"names": ["a", "b"]}, "report": {"text": "ok"}}
    run = Run(definition, {"names": ["a", "b"]}, answers, "send", {"city": "Bern"})
    assert run.result.success, run.result.error
    assert sorted(asked["context"]["item"] for asked in run.asked) == ["a", "b"]
    results = run.inputs[-1]["entries"]
    assert [r["enter"]["response"]["city"] for r in results] == ["Bern", "Bern"]


# ------------------------------------------------------------ branches


def branches_workflow() -> Dict[str, Any]:
    """Two steps for refunds, one for anything else, and a step that reads both branches."""
    kind = {"type": "string", "enum": ["refund", "question"]}
    return assemble(
        [
            subtask("classify", {"text": "workflow_input.text"}, {"kind": kind}),
            # In the wrong order: the group runs them by their dependencies
            subtask(
                "write_refund", {"sum": "find_sum.output.sum"}, {"note": STRING}, False, ["route"]
            ),
            subtask("find_sum", {"text": "workflow_input.text"}, {"sum": NUMBER}, False, ["route"]),
            subtask("answer", {"text": "workflow_input.text"}, {"note": STRING}),
            subtask(
                "send",
                {"refund": "write_refund.output.note", "reply": "answer.output.note"},
                {"sent": STRING},
                True,
            ),
        ],
        [
            control(
                "route",
                "switch",
                branches=[
                    branch("refund", "write_refund", "find_sum"),
                    branch("default", "answer"),
                ],
            )
        ],
        {"route": "classify.output.kind"},
    )


@pytest.mark.parametrize(
    "kind,ran,given",
    [
        ("refund", ["find_sum", "write_refund"], {"refund": "R"}),
        ("question", ["answer"], {"reply": "A"}),
    ],
)
def test_only_the_matching_branch_runs(kind: str, ran: List[str], given: Dict[str, Any]) -> None:
    definition = branches_workflow()
    group = by_id(definition)["route_refund"]
    assert group["group_nodes"] == ["find_sum", "write_refund"]
    answers = {
        "classify": {"kind": kind},
        "find_sum": {"sum": 3},
        "write_refund": {"note": "R"},
        "answer": {"note": "A"},
        "send": {"sent": "yes"},
    }
    run = Run(definition, {"text": "x"}, answers)
    assert run.result.success, run.result.error
    assert run.ran == ["classify", *ran, "send"]
    assert run.inputs[-1] == given
    assert run.result.output == {"sent": "yes"}


def test_a_boolean_switch_matches() -> None:
    definition = assemble(
        [
            subtask("judge", {"text": "workflow_input.text"}, {"ok": {"type": "boolean"}}),
            subtask("go", {"text": "workflow_input.text"}, {"id": STRING}, True),
        ],
        [control("route", "switch", branches=[branch("true", "go")])],
        {"route": "judge.output.ok"},
    )
    run = Run(definition, {"text": "x"}, {"judge": {"ok": True}, "go": {"id": "1"}})
    assert run.result.output == {"go": {"id": "1"}}


def test_a_field_only_a_condition_reads_is_a_workflow_input() -> None:
    definition = assemble(
        [subtask("go", {"text": "workflow_input.text"}, {"id": STRING}, True)],
        [control("check", "condition", branches=[branch("true", "go")])],
        {"check": "workflow_input.urgent == true"},
    )
    schema = definition["workflow_input"]["schema"]["inline"]
    assert schema["required"] == ["text", "urgent"]
    run = Run(definition, {"text": "x", "urgent": False}, {"go": {"id": "1"}})
    assert run.result.success, run.result.error
    assert run.ran == [] and run.result.output == {}


def test_a_field_a_condition_reads_becomes_required() -> None:
    extract = copy.deepcopy(EXTRACT)
    extract["output_contract"]["schema"]["required"] = []
    definition = assemble([extract, BOOK], APPROVAL_PLAN, OVER_1000)
    schema = by_id(definition)["extract"]["agent_component"]["output_schema"]["inline"]
    assert schema["required"] == ["amount"]
    assert extract["output_contract"]["schema"]["required"] == []


# ------------------------------------------------------------ loops


def loop_workflow() -> Dict[str, Any]:
    """Each invoice is read; one over 1,000 also needs an approval; then a report of all."""
    return assemble(
        [
            subtask(
                "read",
                {"invoice": "each_current_item.output"},
                {"amount": NUMBER},
                dependencies=["each"],
            ),
            subtask(
                "flag",
                {"vendor": "each_current_item.output.vendor", "amount": "read.output.amount"},
                {"flag": STRING},
            ),
            subtask("note", {"flag": "flag.output.flag"}, {"text": STRING}),
            subtask("report", {"notes": "note.output"}, {"report": STRING}, True, ["each"]),
        ],
        [
            control("each", "for_each", steps=["note", "check", "read"]),
            control("check", "condition", branches=[branch("true", "flag")]),
        ],
        {"each": "workflow_input.invoices", "check": "read.output.amount > 1000"},
    )


def test_a_loop_runs_its_steps_for_each_item() -> None:
    definition = loop_workflow()
    nodes = by_id(definition)
    assert nodes["each"]["loop_config"]["loop_body"] == ["read", "check", "note"]
    assert definition["workflow_input"]["schema"]["inline"]["properties"]["invoices"] == {
        "type": "array"
    }
    answers = {
        "read": lambda given: {"amount": given["invoice"]["amount"]},
        "flag": lambda given: {"flag": f"big: {given['vendor']}"},
        "note": lambda given: {"text": given.get("flag", "small")},
        "report": {"report": "done"},
    }
    invoices = [{"amount": 5000, "vendor": "a"}, {"amount": 1, "vendor": "b"}]
    run = Run(definition, {"invoices": invoices}, answers)
    assert run.result.success, run.result.error
    # The report reads every item's result; the second item didn't get the first one's flag
    notes = run.inputs[-1]["notes"]
    assert [item["note"]["text"] for item in notes] == ["big: a", "small"]


def test_a_final_step_in_a_loop_outputs_all_results() -> None:
    definition = assemble(
        [
            subtask(
                "list_all",
                {"text": "workflow_input.text"},
                {"words": {"type": "array", "items": STRING}},
            ),
            subtask("translate", {"word": "each_current_item.output"}, {"word": STRING}, True),
        ],
        [control("each", "for_each", steps=["translate"])],
        {"each": "list_all.output.words"},
    )
    answers = {
        "list_all": {"words": ["a", "b"]},
        "translate": lambda given: {"word": given["word"] * 2},
    }
    run = Run(definition, {"text": "x"}, answers)
    assert run.result.success, run.result.error
    assert run.result.output == {
        "iterations": 2,
        "results": [{"translate": {"word": "aa"}}, {"translate": {"word": "bb"}}],
    }


def test_nested_loops_read_the_items_of_both() -> None:
    orders = {
        "type": "array",
        "items": {"type": "object", "properties": {"lines": {"type": "array"}}},
    }
    definition = assemble(
        [
            subtask("load", {"text": "workflow_input.text"}, {"orders": orders}),
            subtask(
                "price",
                {"order": "orders_current_item.output", "line": "lines_current_item.output"},
                {"sum": NUMBER},
                True,
            ),
        ],
        [
            control("orders", "for_each", steps=["lines"]),
            control("lines", "for_each", steps=["price"]),
        ],
        {"orders": "load.output.orders", "lines": "orders_current_item.output.lines"},
    )
    answers = {
        "load": {"orders": [{"lines": [1, 2]}, {"lines": [3]}]},
        "price": lambda given: {"sum": given["line"]},
    }
    run = Run(definition, {"text": "x"}, answers)
    assert run.result.success, run.result.error
    assert sorted(given["line"] for given in run.inputs[1:]) == [1, 2, 3]


# ------------------------------------------------------------ what can't be built


@pytest.mark.parametrize(
    "expression,reason",
    [
        (None, "nothing for it to read"),
        ("extract.output.total > 1000", "no data contract has the field"),
        ("missing.output.total > 1000", "unknown step"),
        ("extract.amount > 1000", "neither a workflow input nor"),
        ("extract.output.amount > 1000 and extract.output.amount < 5", "is not a value"),
        ("extract.output.amount > high", "is not a value"),
        ("extract.output.vendor > 1000", "is not a number"),
        ("extract.output.kind == 'approved'", "is never 'approved'"),
        ("book.output.id == 'x'", "would have to run between"),
        ("len(extract.output.amount)", "not an expression"),
    ],
)
def test_a_condition_that_cannot_be_evaluated_is_reported(
    expression: Optional[str], reason: str
) -> None:
    extract = copy.deepcopy(EXTRACT)
    extract["output_contract"]["schema"]["properties"].update(
        vendor=STRING, kind={"enum": ["ok", "bad"]}
    )
    warnings: List[str] = []
    expressions = {"check": expression} if expression else {}
    nodes = by_id(assemble([extract, BOOK], APPROVAL_PLAN, expressions, warnings))
    assert len(warnings) == 1 and "'check' (condition: What check is for)" in warnings[0]
    assert reason in warnings[0]
    # The approval is always asked instead, and the booking still waits for it
    assert "check" not in nodes and nodes["approve"]["node_type"] == "human"
    assert nodes["book"]["dependencies"] == ["extract", "approve"]


@pytest.mark.parametrize(
    "plan,reason",
    [
        ([control("check", "condition", branches=[branch("false", "book")])], "'true'"),
        ([control("check", "condition", branches=[branch("true", "nope")])], "unknown steps"),
        ([control("check", "condition")], "no steps"),
        ([control("check", "switch", branches=[branch("default", "book")])], "only a default"),
        ([control("check", "for_each", steps=["check"])], "contains itself"),
        (
            [control("check", "switch", branches=[branch("a", "book"), branch("b", "book")])],
            "more than one of its branches",
        ),
        ([control("again", "unsupported")], "no node for it"),
    ],
)
def test_a_plan_that_cannot_be_built_is_reported(plan: List[Dict[str, Any]], reason: str) -> None:
    warnings: List[str] = []
    definition = assemble([EXTRACT, BOOK], plan, OVER_1000, warnings)
    assert len(warnings) == 1 and reason in warnings[0]
    assert set(by_id(definition)) == {"extract", "book"}


def test_a_step_belongs_to_one_container() -> None:
    warnings: List[str] = []
    plan = [
        control("check", "condition", branches=[branch("true", "book")]),
        control("each", "for_each", steps=["book"]),
    ]
    definition = assemble([EXTRACT, BOOK], plan, OVER_1000, warnings)
    assert any("also belong to" in warning for warning in warnings)
    assert "book" in by_id(definition)


def test_a_loop_that_cannot_be_built_gives_its_steps_the_whole_source() -> None:
    warnings: List[str] = []
    definition = assemble(
        [EXTRACT, subtask("use", {"item": "each_current_item.output"}, {"id": STRING}, True)],
        [control("each", "for_each", steps=["use"])],
        {"each": "extract.output.amount"},
        warnings,
    )
    assert "is not a list" in warnings[0]
    assert by_id(definition)["use"]["input_mapping"] == {"item": {"from": "extract.output"}}


def test_leaving_a_condition_out_does_not_make_its_steps_wait_for_each_other() -> None:
    warnings: List[str] = []
    extract = copy.deepcopy(EXTRACT)
    extract["dependencies"] = ["check"]
    plan = [control("check", "condition", branches=[branch("true", "book")])]
    definition = assemble([extract, BOOK], plan, OVER_1000, warnings)
    assert len(warnings) == 1
    assert by_id(definition)["extract"]["dependencies"] == []


def test_a_condition_cannot_read_a_step_of_another_branch() -> None:
    warnings: List[str] = []
    assemble(
        [EXTRACT, subtask("maybe", {"a": "extract.output.amount"}, {"n": NUMBER}), BOOK],
        [
            control("first", "condition", branches=[branch("true", "maybe")]),
            control("check", "condition", branches=[branch("true", "book")]),
        ],
        {"first": "extract.output.amount > 1", "check": "maybe.output.n > 1"},
        warnings,
    )
    assert len(warnings) == 1 and "'maybe' runs in a branch" in warnings[0]


def test_an_approval_is_never_left_out() -> None:
    with pytest.raises(WorkflowAssemblyError, match="Duplicate"):
        assemble([EXTRACT, BOOK], [control("extract", "approval")], {})


# ------------------------------------------------------------ combined results

PROS = subtask("find_pros", {"text": "workflow_input.text"}, {"pros": LIST, "sources": LIST})
CONS = subtask("find_cons", {"text": "workflow_input.text"}, {"cons": LIST, "sources": LIST})
BOTH = ["find_pros", "find_cons"]
FOUND = {
    "find_pros": {"pros": ["fast"], "sources": ["a"]},
    "find_cons": {"cons": ["loud"], "sources": ["b"]},
}
MERGED = {"pros": ["fast"], "cons": ["loud"], "sources": ["a", "b"]}


def test_merged_results_are_the_output_without_a_model() -> None:
    subtasks = [{**s, "output_contract": {**s["output_contract"]}} for s in (PROS, CONS)]
    for each in subtasks:
        each["output_contract"]["is_final_output"] = True
    definition = assemble(subtasks, [control("both", "merge", dependencies=BOTH)], {})
    node = by_id(definition)["both"]
    assert node["node_type"] == "aggregator" and node["dependencies"] == BOTH
    assert node["aggregation_config"] == {"strategy": "merge", "source_nodes": BOTH}
    schema = definition["workflow_output"]["schema"]["inline"]
    assert sorted(schema["required"]) == ["cons", "pros", "sources"]
    run = Run(definition, {"text": "x"}, FOUND)
    assert run.result.success, run.result.error
    assert run.result.output == MERGED and sorted(run.ran) == sorted(BOTH)


def test_a_step_reads_merged_results() -> None:
    judge = subtask(
        "judge", {"pros": "both.output.pros", "all": "both.output"}, {"ok": STRING}, True
    )
    definition = assemble([PROS, CONS, judge], [control("both", "merge", dependencies=BOTH)], {})
    assert by_id(definition)["judge"]["dependencies"] == ["both"]
    run = Run(definition, {"text": "x"}, {**FOUND, "judge": {"ok": "yes"}})
    assert run.result.output == {"ok": "yes"}, run.result.error
    assert run.inputs[-1] == {"pros": ["fast"], "all": MERGED}


@pytest.mark.parametrize("kind,field", [("a", "refund"), ("b", "answer")])
def test_a_merge_takes_the_branch_that_ran(kind: str, field: str) -> None:
    """Branches that exclude each other may share a field; one only a branch has is optional."""
    note = {"note": STRING}
    subtasks = [
        subtask("classify", {"text": "workflow_input.text"}, {"kind": STRING}),
        subtask("pay", {"text": "workflow_input.text"}, {"refund": STRING, **note}),
        subtask("reply", {"text": "workflow_input.text"}, {"answer": STRING, **note}),
        subtask(
            "log", {"refund": "either.output.refund", "note": "either.output.note"}, note, True
        ),
    ]
    plan = [
        control("route", "switch", branches=[branch("a", "pay"), branch("b", "reply")]),
        control("either", "merge", dependencies=["pay", "reply"]),
    ]
    definition = assemble(subtasks, plan, {"route": "classify.output.kind"})
    answers = {
        "classify": {"kind": kind},
        "pay": {"refund": "r", "note": "paid"},
        "reply": {"answer": "x", "note": "replied"},
        "log": {"note": "done"},
    }
    run = Run(definition, {"text": "x"}, answers)
    assert run.result.output == {"note": "done"}, run.result.error
    expected = {"a": {"refund": "r", "note": "paid"}, "b": {"note": "replied"}}[kind]
    assert run.inputs[-1] == expected


def drafts() -> List[Dict[str, Any]]:
    draft = {"draft": STRING, "score": NUMBER}
    return [subtask(name, {"text": "workflow_input.text"}, draft) for name in ("short", "long")]


def test_the_best_result_goes_on() -> None:
    subtasks = [*drafts(), subtask("send", {"draft": "best.output.draft"}, {"id": STRING}, True)]
    plan = [
        control("best", "pick_best", dependencies=["short", "long"]),
        control("good", "condition", branches=[branch("true", "send")]),
    ]
    expressions = {"best": "score", "good": "best.output.score > 5"}
    definition = assemble(subtasks, plan, expressions)
    assert by_id(definition)["best"]["aggregation_config"] == {
        "strategy": "best_score",
        "source_nodes": ["short", "long"],
        "score_field": "score",
    }
    answers = {
        "short": {"draft": "s", "score": 3},
        "long": {"draft": "l", "score": 8},
        "send": {"id": "1"},
    }
    run = Run(definition, {"text": "x"}, answers)
    assert run.result.output == {"send": {"id": "1"}}, run.result.error
    assert run.inputs[-1] == {"draft": "l"}


def test_results_are_merged_for_each_item() -> None:
    pros, cons = copy.deepcopy([PROS, CONS])
    for each in (pros, cons):
        each["input_contract"]["sources"]["text"]["from"] = "each_current_item.output"
    plan = [
        control("each", "for_each", steps=["find_pros", "find_cons", "both"]),
        control("both", "merge", dependencies=BOTH),
    ]
    run = Run(
        assemble([pros, cons], plan, {"each": "workflow_input.texts"}), {"texts": ["x", "y"]}, FOUND
    )
    assert run.result.success, run.result.error
    assert [item["both"] for item in run.result.output["results"]] == [MERGED, MERGED]


@pytest.mark.parametrize(
    "plan,expressions,reason",
    [
        ([control("m", "merge", dependencies=["short", "long"])], {}, "both have the field"),
        ([control("m", "merge", dependencies=["short"])], {}, "at least two steps"),
        ([control("m", "merge", dependencies=["short", "blob"])], {}, "fields of 'blob' are not"),
        ([control("m", "pick_best", dependencies=["short", "long"])], {}, "no field with the"),
        ([control("m", "pick_best", dependencies=["short", "long"])], {"m": "draft"}, "not a num"),
        ([control("m", "pick_best", dependencies=["short", "blob"])], {"m": "score"}, "no data"),
    ],
)
def test_results_that_cannot_be_combined_are_read_one_by_one(
    plan: List[Dict[str, Any]], expressions: Dict[str, str], reason: str
) -> None:
    blob = subtask("blob", {"text": "workflow_input.text"}, {})
    reader = subtask("reader", {"draft": "m.output.draft"}, {"ok": STRING}, True)
    warnings: List[str] = []
    definition = assemble([*drafts(), blob, reader], plan, expressions, warnings)
    assert len(warnings) == 1 and reason in warnings[0], warnings
    node = by_id(definition)["reader"]
    sources = plan[0]["dependencies"]
    assert node["input_mapping"] == {s: {"from": f"{s}.output"} for s in sources}
    assert node["agent_component"]["input_schema"]["inline"]["required"] == sources


def test_merges_of_each_other_are_left_out() -> None:
    plan = [
        control("one", "merge", dependencies=["find_pros", "two"]),
        control("two", "merge", dependencies=["find_cons", "one"]),
    ]
    reader = subtask("reader", {"all": "one.output"}, {"ok": STRING}, True)
    warnings: List[str] = []
    definition = assemble([PROS, CONS, reader], plan, {}, warnings)
    assert "'one'" in warnings[0] and "combines its own result" in warnings[0]
    assert by_id(definition)["reader"]["dependencies"][0] == "find_pros"


def test_a_loop_of_only_a_merge_that_is_left_out() -> None:
    plan = [
        control("each", "for_each", steps=["both"]),
        control("both", "merge", dependencies=["find_pros"]),
    ]
    reader = subtask("reader", {"all": "each.output"}, {"ok": STRING}, True)
    warnings: List[str] = []
    definition = assemble([PROS, reader], plan, {"each": "workflow_input.texts"}, warnings)
    assert len(warnings) == 2
    assert by_id(definition)["reader"]["input_mapping"] == {"all": {"from": "workflow_input"}}


# ------------------------------------------------------------ one list of types


def test_the_plan_schema_has_the_types_that_can_be_built() -> None:
    step = SchemaLoader().load_schema("common/subtask")["$defs"]["control_flow_step"]
    planned = step["properties"]["type"]
    assert planned["enum"] == [*CONTROL_FLOW_TYPES, "unsupported"]
    assert all(f"{name}:" in planned["description"] for name in planned["enum"])


def test_the_types_become_node_types_of_the_workflow_schema() -> None:
    node_types = SchemaLoader().load_schema("common/enums")["$defs"]["node_type"]["enum"]
    assert {t.node_type for t in CONTROL_FLOW_TYPES.values()} <= set(node_types)


@pytest.mark.parametrize(
    "component,field", [("task_clarifier", "clarify"), ("task_decomposer", "plan")]
)
def test_the_prompts_name_every_type(component: str, field: str) -> None:
    prompt = PromptLoader().load_prompt(component)
    for control_type in CONTROL_FLOW_TYPES.values():
        if getattr(control_type, field):
            assert control_type.says in prompt and getattr(control_type, field) in prompt


def test_the_clarifier_leaves_the_kinds_of_steps_to_the_decomposer() -> None:
    prompt = PromptLoader().load_prompt("task_clarifier")
    assert "`end_to_end_flow.processing.rules`" in prompt
    assert not [name for name in ("switch", "for_each", "`control_flow`") if name in prompt]


# ------------------------------------------------------------ through build()


def test_build_reports_and_builds_control_flow() -> None:
    respond = builder_responder(["RICE", "RICE"])

    def with_control_flow(node_id: str, generated: Any) -> Any:
        answer = respond(node_id, generated)
        if node_id == "decompose_task":
            answer["execution_plan"]["control_flow"] = [
                control("sign_off", "approval", dependencies=["extract_pain_points"]),
                control("until_good", "unsupported"),
            ]
            answer["execution_plan"]["subtasks"] = copy.deepcopy(
                answer["execution_plan"]["subtasks"]
            )
        elif node_id == "design_contracts":
            answer["enriched_subtasks"][1]["dependencies"].append("sign_off")
        return answer

    client = scripted_llm(get_workflow_builder_definition(), with_control_flow)
    result = WorkflowEngine(default_model="gpt-4", llm_client=client).build(
        CLARIFIER_OUTPUT, available_models=MODELS
    )
    assert result.success, result.error
    assert result.output["validation"]["is_valid"]
    assert "until_good" in result.output["validation"]["warnings"][0]
    nodes = by_id(result.output["workflow_definition"])
    assert nodes["sign_off"]["node_type"] == "human"
    assert nodes["write_presentation"]["dependencies"] == ["extract_pain_points", "sign_off"]
