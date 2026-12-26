"""BPMN files as plans of the workflow builder (#505)."""

import json
from typing import Any, Dict, List

import pytest
from jsonschema import Draft7Validator

from agent_framework.core import SchemaLoader, WorkflowEngine, get_workflow_builder_definition
from agent_framework.core.bpmn import MAX_NODES, BpmnError, BpmnProcess, read_bpmn
from agent_framework.core.functions import FunctionContext, choose_plan_function
from agent_framework.tests.test_control_flow import assemble, by_id, subtask
from agent_framework.tests.test_workflow_build import (
    CLARIFIER_OUTPUT,
    MODELS,
    builder_responder,
    scripted_llm,
)

DEFINITIONS = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" id="Definitions_1" '
    'targetNamespace="http://bpmn.io/schema/bpmn">{}</bpmn:definitions>'
)
_KINDS = {
    "start": "startEvent",
    "end": "endEvent",
    "x": "exclusiveGateway",
    "and": "parallelGateway",
    "user": "userTask",
}


def element(kind: str, node_id: str, name: str = "", body: str = "", more: str = "") -> str:
    tag = _KINDS.get(kind, kind)
    return f'<bpmn:{tag} id="{node_id}" name="{name}" {more}>{body}</bpmn:{tag}>'


def flows(*ways: str) -> str:
    """Sequence flows from "a > b > c" (a label after the source: "a:yes > b")."""
    found: List[str] = []
    for way in ways:
        steps = [step.strip() for step in way.split(">")]
        for source, target in zip(steps, steps[1:], strict=False):
            source, _, label = source.partition(":")
            target = target.partition(":")[0]
            found.append(
                f'<bpmn:sequenceFlow id="f_{source}_{target}" name="{label}" '
                f'sourceRef="{source}" targetRef="{target}" />'
            )
    return "".join(found)


def process(*content: str, before: str = "") -> str:
    return DEFINITIONS.format(
        f'{before}<bpmn:process id="Process_1" isExecutable="false">{"".join(content)}</bpmn:process>'
    )


def tasks(*names: str) -> str:
    return "".join(element("task", name, f"Do {name}") for name in names)


def plan_of(result: BpmnProcess) -> Dict[str, Any]:
    """The plan's steps by ID, valid for the contract designer: a subtask's dependencies, or
    a control's type, dependencies and steps."""
    plan = result.execution_plan
    schema = SchemaLoader().get_resolved_schema("data_contract_designer_input_schema")
    Draft7Validator(schema["properties"]["execution_plan"]).validate(plan)
    steps: Dict[str, Any] = {s["subtask_id"]: s["dependencies"] for s in plan["subtasks"]}
    for control in plan.get("control_flow", []):
        if control["type"] != "unsupported":
            inside = control.get("steps") or {
                b["when"]: b["steps"] for b in control.get("branches", [])
            }
            steps[control["control_id"]] = (control["type"], control["dependencies"], inside)
    return steps


def read(*content: str, before: str = "") -> Dict[str, Any]:
    result = read_bpmn(process(*content, before=before))
    assert result.unsupported == []
    return plan_of(result)


START, END = element("start", "s"), element("end", "e")

INVOICE = process(
    element("start", "s", "Invoice received"),
    element(
        "task", "read", "Read invoice", "<bpmn:documentation>Get the amount</bpmn:documentation>"
    ),
    element("x", "g", "Amount over 1,000?"),
    element("user", "ok", "Approve invoice"),
    element("x", "j"),
    element("task", "book", "Book invoice"),
    END,
    flows("s > read > g:Yes > ok > j > book > e", "g:No > j"),
)


def test_sequence_and_parallel_ways_become_dependencies() -> None:
    steps = read(
        START, END, tasks("aa", "bb", "cc", "dd"), element("and", "p"), element("and", "q"),
        flows("s > aa > p > bb > q > dd > e", "p > cc > q"),
    )  # fmt: skip
    assert steps == {
        "do_aa": [],
        "do_bb": ["do_aa"],
        "do_cc": ["do_aa"],
        "do_dd": ["do_bb", "do_cc"],
    }


def test_a_gateway_with_two_ways_is_a_condition_around_its_steps() -> None:
    result = read_bpmn(INVOICE)
    assert plan_of(result) == {
        "read_invoice": [],
        "amount_over_1_000": ("condition", ["read_invoice"], {"true": ["approve_invoice"]}),
        "approve_invoice": ("input", ["read_invoice"], {}),
        "book_invoice": ["amount_over_1_000"],
    }
    assert result.unsupported == [] and result.warnings == []
    descriptions = {
        c["control_id"]: c["description"] for c in result.execution_plan["control_flow"]
    }
    assert descriptions["amount_over_1_000"] == 'Amount over 1,000? True if the answer is "Yes".'
    assert result.execution_plan["subtasks"][0]["description"] == "Read invoice. Get the amount"


def test_the_plan_is_assembled_with_the_same_structure() -> None:
    plan = read_bpmn(INVOICE).execution_plan
    number = {"type": "number"}
    definition = assemble(
        [
            subtask("read_invoice", {"text": "workflow_input.text"}, {"amount": number}),
            subtask("book_invoice", {"amount": "read_invoice.output.amount"}, {"id": number}, True,
                    ["amount_over_1_000"]),
        ],
        plan["control_flow"],
        {"amount_over_1_000": "read_invoice.output.amount > 1000"},
    )  # fmt: skip
    nodes = by_id(definition)
    assert {i: n["node_type"] for i, n in nodes.items()} == {
        "read_invoice": "task", "amount_over_1_000": "conditional", "approve_invoice": "human",
        "book_invoice": "task",
    }  # fmt: skip
    assert nodes["amount_over_1_000"]["conditional_config"]["if_true"] == "approve_invoice"


def test_the_builder_builds_the_plan_without_decomposing_the_task() -> None:
    asked: List[str] = []
    respond = builder_responder(["RICE", "RICE"])

    def answers(node_id: str, generated: Any) -> Any:
        asked.append(node_id)
        answer = respond(node_id, generated)
        if node_id == "design_contracts":
            answer["enriched_subtasks"][1]["dependencies"] = ["check_points"]
        return answer

    plan = read_bpmn(
        process(
            element("task", "a", "Extract pain points"),
            element("user", "b", "Check points"),
            element("task", "c", "Write presentation"),
            flows("a > b > c"),
        )
    ).execution_plan
    client = scripted_llm(get_workflow_builder_definition(), answers)
    result = WorkflowEngine(default_model="gpt-4", llm_client=client).build(
        CLARIFIER_OUTPUT, available_models=MODELS, execution_plan=plan
    )
    assert result.success, result.error
    assert "decompose_task" not in asked
    nodes = by_id(result.output["workflow_definition"])
    assert nodes["check_points"]["node_type"] == "human"
    assert nodes["check_points"]["dependencies"] == ["extract_pain_points"]
    assert "check_points" in nodes["write_presentation"]["dependencies"]


def test_if_only_the_no_way_has_steps_it_is_the_true_branch() -> None:
    content = (START, END, tasks("aa", "bb"), element("x", "g", "Complete?"), element("x", "j"))
    result = read_bpmn(process(*content, flows("s > aa > g:no > bb > j > e", "g:yes > j")))
    assert plan_of(result)["complete"] == ("condition", ["do_aa"], {"true": ["do_bb"]})
    assert 'the answer is "no"' in result.execution_plan["control_flow"][0]["description"]


def test_three_ways_are_a_switch_with_the_default_flow() -> None:
    gateway = element("x", "g", "Category", more='default="f_g_cc"')
    steps = read(
        START, END, tasks("aa", "bb", "cc", "dd"), gateway,
        flows("s > g:Refund > aa > dd > e", "g:Question > bb > dd", "g:Other > cc > dd"),
    )  # fmt: skip
    branches = {"Refund": ["do_aa"], "Question": ["do_bb"], "default": ["do_cc"]}
    assert steps["category"] == ("switch", [], branches)
    assert steps["do_dd"] == ["category"]


def test_branches_that_end_on_their_own_contain_what_follows() -> None:
    steps = read(
        START, END, element("end", "e2"), tasks("aa", "bb", "cc"), element("x", "g", "Valid?"),
        flows("s > g:yes > aa > bb > e", "g:no > cc > e2"),
    )  # fmt: skip
    assert steps["valid"] == ("condition", [], {"true": ["do_aa", "do_bb"], "false": ["do_cc"]})
    assert steps["do_bb"] == ["do_aa"] and steps["do_aa"] == []


def test_gateways_inside_branches_are_nested() -> None:
    steps = read(
        START, END, tasks("aa", "bb", "cc"), element("x", "g", "Big?"), element("x", "h", "Urgent?"),
        element("x", "j"), element("x", "k"),
        flows("s > g:yes > h:yes > aa > j > bb > k > cc > e", "h:no > j", "g:no > k"),
    )  # fmt: skip
    assert steps == {
        "big": ("condition", [], {"true": ["urgent", "do_bb"]}),
        "urgent": ("condition", [], {"true": ["do_aa"]}),
        "do_aa": [],
        "do_bb": ["urgent"],
        "do_cc": ["big"],
    }


def test_a_step_that_several_branches_lead_to_is_built_for_each() -> None:
    result = read_bpmn(
        process(
            START,
            END,
            element("end", "e2"),
            tasks("aa", "bb", "no"),
            element("x", "g", "Valid?"),
            element("x", "h", "In budget?"),
            flows("s > g:yes > aa > h:yes > bb > e", "g:no > no > e2", "h:no > no"),
        )  # fmt: skip
    )
    steps = plan_of(result)
    assert steps["valid"][2]["true"] == ["do_aa", "in_budget"]
    assert set(steps) == {"valid", "in_budget", "do_aa", "do_bb", "do_no", "do_no_2"}
    assert result.warnings == ["Several branches lead to 'Do no': it is built once for each."]


def test_multi_instance_and_subprocesses() -> None:
    multi = "<bpmn:multiInstanceLoopCharacteristics />"
    steps = read(
        START, END, tasks("aa", "zz"), element("task", "check", "Check line", multi),
        element("subProcess", "each", "Per customer", multi + element("start", "s1")
                + tasks("bb", "cc") + element("end", "e1") + flows("s1 > bb > cc > e1")),
        element("subProcess", "sub", "Close", element("start", "s2") + tasks("dd")
                + element("end", "e2") + flows("s2 > dd > e2")),
        flows("s > aa > check > each > sub > zz > e"),
    )  # fmt: skip
    assert steps == {
        "do_aa": [],
        "check_line": [],
        "each_check_line": ("for_each", ["do_aa"], ["check_line"]),
        "do_bb": [],
        "do_cc": ["do_bb"],
        "each_per_customer": ("for_each", ["each_check_line"], ["do_bb", "do_cc"]),
        "do_dd": ["each_per_customer"],
        "do_zz": ["do_dd"],
    }


def test_lanes_annotations_and_data_are_in_the_descriptions() -> None:
    association = (
        '<bpmn:dataInputAssociation id="i"><bpmn:sourceRef>ref</bpmn:sourceRef>'
        "</bpmn:dataInputAssociation>"
    )
    result = read_bpmn(
        process(
            '<bpmn:laneSet id="l"><bpmn:lane id="l1" name="Accounting">'
            "<bpmn:flowNodeRef>t</bpmn:flowNodeRef></bpmn:lane></bpmn:laneSet>",
            '<bpmn:dataObjectReference id="ref" name="Invoice PDF" dataObjectRef="d" />',
            '<bpmn:dataObject id="d" />',
            '<bpmn:textAnnotation id="n"><bpmn:text>Only net amounts</bpmn:text></bpmn:textAnnotation>',
            '<bpmn:association id="as" sourceRef="t" targetRef="n" />',
            element("task", "t", "Sum up", association),
            before='<bpmn:collaboration id="c"><bpmn:participant id="p" name="Billing" '
            'processRef="Process_1" /></bpmn:collaboration>',
        )
    )
    assert result.name == "Billing"
    step = result.execution_plan["subtasks"][0]
    assert "Done by: Accounting." in step["description"]
    assert "Only net amounts" in step["description"]
    assert step["inputs_description"] == "Invoice PDF"
    assert result.execution_plan["type"] == "single_task"


@pytest.mark.parametrize(
    ("content", "message", "left"),
    [
        (element("intermediateCatchEvent", "w", "One day", "<bpmn:timerEventDefinition />")
         + flows("s > aa > w > bb > e"), "'One day' (timer): nothing waits for it", {"do_bb": ["do_aa"]}),
        (element("callActivity", "w", "Check credit") + flows("s > aa > w > bb > e"),
         "call of another process 'Check credit'", {"do_bb": ["do_aa"]}),
        (element("receiveTask", "w", "Get reply") + flows("s > aa > w > bb > e"),
         "receive task 'Get reply'", {"do_bb": ["do_aa"]}),
        (element("x", "w", "Good?") + flows("s > aa > w:yes > bb > e", "w:no > aa"),
         "arrow from 'Good?' back to 'Do aa'", {"do_bb": ["do_aa"]}),
        (element("inclusiveGateway", "w", "Which?") + flows("s > w > aa > e", "w > bb > e"),
         "gateway 'Which?': all its ways are followed", {"do_bb": []}),
        (element("boundaryEvent", "w", "Too late", more='attachedToRef="aa"') + tasks("cc")
         + flows("s > aa > bb > e", "w > cc > e"),
         "'Too late' at 'Do aa': it is left out, with 'Do cc'", {"do_bb": ["do_aa"]}),
    ],
)  # fmt: skip
def test_what_can_not_be_converted_is_named(
    content: str, message: str, left: Dict[str, Any]
) -> None:
    result = read_bpmn(process(START, END, tasks("aa", "bb"), content))
    assert len(result.unsupported) == 1 and message in result.unsupported[0]
    assert plan_of(result) == {"do_aa": [], **left}
    # The build reports it too
    assert result.execution_plan["control_flow"][-1]["type"] == "unsupported"


def test_calls_with_a_workflow_become_steps_that_run_it() -> None:
    each = "<bpmn:multiInstanceLoopCharacteristics />"
    xml = process(
        START,
        END,
        element("callActivity", "c1", "Check", more='calledElement="p:check_credit"'),
        element("callActivity", "c2", "Notify every customer", each),
        element("callActivity", "c3", "Archive"),
        flows("s > c1 > c2 > c3 > e"),
    )
    result = read_bpmn(xml, {"c1": "credit.json", "c2": "notify.json"})
    assert [(c.id, c.name, c.called) for c in result.calls] == [
        ("c1", "Check", "check_credit"),
        ("c2", "Notify every customer", ""),
        ("c3", "Archive", ""),
    ]
    assert result.unsupported == ["The call of another process 'Archive': it is left out."]
    assert "check" not in {gap["step_id"] for gap in result.gaps}  # the workflow says what it does
    steps = plan_of(result)
    (looped,) = [step for step in steps.values() if step[:1] == ("for_each",)]
    assert looped[1] == ["check"]
    runs = {s["subtask_id"]: s["workflow"] for s in result.execution_plan["subtasks"]}
    assert runs == {"check": "credit.json", looped[2][0]: "notify.json"}
    alone = read_bpmn(xml)  # still readable: a workflow can be chosen for each
    assert len(alone.unsupported) == 3 and alone.execution_plan["subtasks"] == []


def test_a_start_trigger_is_only_a_warning() -> None:
    timer = element("start", "s", "Every Monday", "<bpmn:timerEventDefinition />")
    result = read_bpmn(process(timer, tasks("aa"), flows("s > aa")))
    assert result.unsupported == [] and "'Every Monday' (timer)" in result.warnings[0]


@pytest.mark.parametrize(
    ("xml", "message"),
    [
        ("no xml", "not valid XML"),
        ("<a/>", "not a BPMN 2.0 process"),
        ('<!DOCTYPE a [<!ENTITY x "y">]><a>&x;</a>', "document type declaration"),
        (DEFINITIONS.format(""), "no process with steps"),
        (process(START, element("x", "g"), END, flows("s > g > e")), "no task that can be converted"),
        (process(tasks(*[f"t{n}" for n in range(MAX_NODES + 1)])), "more than"),
        (process(START, element("and", "p"), element("x", "g"), tasks("aa", "bb", "cc"),
                 flows("s > p > g:yes > aa > bb", "g:no > cc", "p > aa")), "entered from outside"),
    ],
)  # fmt: skip
def test_refused_files(xml: str, message: str) -> None:
    with pytest.raises(BpmnError, match=message):
        read_bpmn(xml)


def test_two_processes_are_refused() -> None:
    two = "".join(
        f'<bpmn:process id="p{n}" name="P{n}">{tasks("t")}</bpmn:process>'.replace('id="t"', f'id="t{n}"')
        for n in (1, 2)
    )  # fmt: skip
    with pytest.raises(BpmnError, match=r"2 processes \('P1', 'P2'\)"):
        read_bpmn(DEFINITIONS.format(two))


def test_names_become_unique_ids() -> None:
    content = "".join(
        element("task", f"t{n}", name) for n, name in enumerate(["Prüfen", "Prüfen", "1.", ""])
    )
    assert set(read(content)) == {"prufen", "prufen_2", "step_1", "step_1_2"}


def test_gaps_are_what_a_name_leaves_open() -> None:
    xml = process(
        element("task", "a", "Check"),
        element("x", "g", "OK?"),
        element("task", "b", "Book the invoice"),
        element("task", "c", "Return the invoice"),
        flows("a > g:Yes > b", "g:No > c"),
    )
    gaps = {gap["step_id"]: gap["question"] for gap in read_bpmn(xml).gaps}
    assert set(gaps) == {"whole_process", "check", "ok"}
    assert gaps["ok"] == (
        "How is it decided at the gateway 'OK?' where to go ('Book the invoice', "
        "'Return the invoice')?"
    )


def test_a_clear_process_has_no_gaps() -> None:
    about = "<bpmn:documentation>Takes an order, returns its price</bpmn:documentation>"
    xml = process(about, element("task", "a", "Calculate the price"))
    assert read_bpmn(xml).gaps == []


def test_details_change_only_the_descriptions_and_open_gaps_are_reported() -> None:
    given = read_bpmn(INVOICE).execution_plan
    before = json.dumps(given)
    details = [
        {"step_id": "amount_over_1_000", "details": "Euros, without tax."},
        {"step_id": "new_step", "details": "Send a mail."},
    ]
    gaps = [
        {"step_id": "amount_over_1_000", "question": "Which limit?"},
        {"step_id": "whole_process", "question": "What goes in?"},
    ]
    plan = choose_plan_function(
        {"given": given, "step_details": details, "gaps": gaps}, FunctionContext("plan")
    )["execution_plan"]
    assert json.dumps(given) == before
    *controls, unknown, left_open = plan["control_flow"]
    assert unknown["description"] == "No step 'new_step' for: Send a mail."
    assert left_open["description"] == "Left open: What goes in?"
    assert {unknown["type"], left_open["type"]} == {"unsupported"}
    condition = next(c for c in controls if c["control_id"] == "amount_over_1_000")
    assert condition["description"].endswith('"Yes". Euros, without tax.')
    condition["description"] = condition["description"].removesuffix(" Euros, without tax.")
    assert {**plan, "control_flow": controls} == given
