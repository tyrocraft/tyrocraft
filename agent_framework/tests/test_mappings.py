"""Fixed values, templates and list fields in ``input_mapping`` (#530)."""

import copy
from typing import Any, Dict, List, Optional

import pytest

pytest.importorskip("mcp")

from agent_framework.basic_tools_server import build_server  # noqa: E402
from agent_framework.core import (  # noqa: E402
    SchemaLoader,
    WorkflowEngine,
    get_workflow_builder_definition,
)
from agent_framework.core.agent_memory import (  # noqa: E402
    lesson_for_upstream,
    lesson_from_reason,
    lessons_from_edits,
)
from agent_framework.core.availability import uses_available  # noqa: E402
from agent_framework.core.contract_batches import join_contracts  # noqa: E402
from agent_framework.core.data_router import DataRouter  # noqa: E402
from agent_framework.core.dependency_graph import upstream_node_ids  # noqa: E402
from agent_framework.core.workflow_exceptions import DataRoutingError  # noqa: E402
from agent_framework.core.workflow_validator import WorkflowValidator  # noqa: E402
from agent_framework.tests.test_control_flow import (  # noqa: E402
    NUMBER,
    STRING,
    assemble,
    branch,
    by_id,
    control,
    subtask,
)
from agent_framework.tests.test_workflow_build import (  # noqa: E402
    CLARIFIER_OUTPUT,
    MODELS,
    builder_responder,
    scripted_llm,
)

# ------------------------------------------------------------ what a value becomes


def route(entry: Dict[str, Any], **workflow_input: Any) -> Any:
    """The field that a mapping gives; "<nothing>" if it gives none."""
    router = DataRouter(workflow_input, available={"models": [{"model_id": "m"}]})
    router.store_output("load", {"amount": 5, "items": [{"n": 1}, {}, {"n": None}, {"n": 3}]})
    return router.route_input({"field": entry}, "node").get("field", "<nothing>")


@pytest.mark.parametrize(
    "value", ["km", 5, 1.5, True, False, None, "", [], {}, [1, {"a": None}], "$5", "{x}", "a $ {b}"]
)
def test_a_fixed_value_is_passed_on_as_it_is(value: Any) -> None:
    assert route({"value": value}) == value


def test_a_fixed_value_is_not_shared_between_runs() -> None:
    entry = {"value": {"list": []}}
    route(entry)["list"].append(1)
    assert entry == {"value": {"list": []}}


@pytest.mark.parametrize(
    "found, text",
    [
        ("Ann", "<Ann>"),
        ("", "<>"),
        ('say "ä"', '<say "ä">'),
        (5, "<5>"),
        (1.5, "<1.5>"),
        (-2.0, "<-2.0>"),
        (True, "<true>"),
        ([1, "ä", None], '<[1, "ä", null]>'),
        ({"a": False}, '<{"a": false}>'),
        ("${workflow_input.y}", "<${workflow_input.y}>"),  # what is read is no template
    ],
)
def test_in_a_text_or_alone(found: Any, text: str) -> None:
    assert route({"value": "<${workflow_input.x}>"}, x=found) == text
    alone = route({"value": "${workflow_input.x}"}, x=found)
    assert alone == found and type(alone) is type(found)


def test_templates_are_found_at_any_depth() -> None:
    entry = {
        "value": {
            "${load.output.amount}": [
                "${load.output.amount}",
                {"b": "${available.models.0.model_id}"},
            ]
        }
    }
    assert route(entry) == {"${load.output.amount}": [5, {"b": "m"}]}
    assert route({"value": "${load.output.amount}+${load.output.items.0.n}"}) == "5+1"


@pytest.mark.parametrize(
    "value, text",
    [
        (r"\${x}", "${x}"),
        (r"\${load.output.amount} is ${load.output.amount}", "${load.output.amount} is 5"),
        ("$${load.output.amount}", "$5"),
        (r"\n $ {", r"\n $ {"),
    ],
)
def test_a_literal_template(value: str, text: str) -> None:
    assert route({"value": value}) == text


@pytest.mark.parametrize(
    "value", ["${workflow_input.x}", "a ${workflow_input.x}", ["${workflow_input.x}"]]
)
@pytest.mark.parametrize("given", [{}, {"x": None}])
def test_a_missing_value(value: Any, given: Dict[str, Any]) -> None:
    with pytest.raises(DataRoutingError, match="field 'field'.*'workflow_input.x'"):
        route({"value": value}, **given)
    assert route({"value": value, "default": "d"}, **given) == "d"
    assert route({"value": value, "optional": True}, **given) == "<nothing>"


# ------------------------------------------------------------ one field of every item


@pytest.mark.parametrize(
    "items, transform, found",
    [
        ([{"n": 1}, {"n": 2}], "*.n", [1, 2]),
        ([{"n": 1}, {}, {"n": None}, None, 7, {"n": 0}], "*.n", [1, 0]),  # without the gaps
        ([{"a": {"n": 1}}, {"a": None}, {"b": 2}], "*.a.n", [1]),
        ([[1, 2], [3]], "*.1", [2]),
        (["ab", "c"], "*.length", [2, 1]),
        ([{"n": 1}, None], "*", [{"n": 1}]),
        ([{"typo": 1}], "*.n", []),
        ([], "*.n", []),
        ([{"l": [{"n": 1}, {"n": 2}]}, {"l": []}, {}], "*.l.*.n", [[1, 2], []]),
    ],
)
def test_a_field_of_every_item(items: List[Any], transform: str, found: List[Any]) -> None:
    assert route({"from": "workflow_input.items", "transform": transform}, items=items) == found


@pytest.mark.parametrize("value", [{"n": 1}, "text", 5])
def test_items_of_no_list_fail(value: Any) -> None:
    with pytest.raises(
        DataRoutingError, match=r"'workflow_input.x' - '\*' takes the items of a list"
    ):
        route({"from": "workflow_input.x", "transform": "*.n"}, x=value)


def test_a_transform_of_a_value() -> None:
    assert route({"value": "${load.output.items}", "transform": "*.n"}) == [1, 3]


# ------------------------------------------------------------ workflows


def tool(node_id: str, name: str, mapping: Dict[str, Any], *dependencies: str) -> Dict[str, Any]:
    return {
        "node_id": node_id,
        "node_type": "tool",
        "dependencies": list(dependencies),
        "tool_config": {"server": "basic-tools", "tool": name},
        "input_mapping": mapping,
    }


def workflow(*nodes: Dict[str, Any]) -> Dict[str, Any]:
    nodes = copy.deepcopy(nodes)
    nodes[-1]["output_mapping"] = {"is_workflow_output": True, "consumed_by": []}
    anything = {"schema": {"source_type": "inline", "inline": {"type": "object"}}}
    return {
        "workflow_id": "without_model",
        "workflow_name": "Without a model",
        "description": "Tools without a model",
        "version": "1.0.0",
        "execution_strategy": "dag",
        "workflow_input": anything,
        "workflow_output": {**anything, "source_nodes": [nodes[-1]["node_id"]]},
        "nodes": list(nodes),
    }


def run(definition: Dict[str, Any], **workflow_input: Any) -> Any:
    engine = WorkflowEngine(mcp_servers={"basic-tools": build_server()})  # no LLM client
    return engine.execute(definition, workflow_input)


CONVERT = {
    "value": {"from": "each_current_item.output"},
    "from_unit": {"value": "km"},
    "to_unit": {"value": "m"},
}


def test_the_steps_of_the_issue_run_without_a_model() -> None:
    numbers = {"numbers": {"from": "workflow_input.numbers"}}
    assert run(workflow(tool("sum", "aggregate", numbers)), numbers=[1, 2]).output["sum"] == 3

    convert = {**CONVERT, "value": {"from": "workflow_input.distance"}}
    assert (
        run(workflow(tool("convert", "convert_units", convert)), distance=2).output["value"] == 2000
    )

    vat = {"expressions": {"value": ["(${load.output.sum}) * 1.19"]}}
    result = run(
        workflow(tool("load", "aggregate", numbers), tool("vat", "calculate", vat, "load")),
        numbers=[60, 40],
    )
    assert result.success, result.error
    assert result.output["results"][0]["value"] == 119

    loop = {
        "node_id": "each",
        "node_type": "loop",
        "dependencies": [],
        "loop_config": {
            "condition_type": "for_each",
            "iterate_over": "workflow_input.distances",
            "loop_body": ["convert"],
            "max_iterations": 10,
        },
    }
    total = {"numbers": {"from": "each.output.results", "transform": "*.convert.value"}}
    definition = workflow(
        loop, tool("convert", "convert_units", CONVERT), tool("total", "aggregate", total, "each")
    )
    result = run(definition, distances=[1, 2.5])
    assert result.success, result.error
    assert result.output["sum"] == 3500


def test_the_error_of_a_missing_value_names_the_path() -> None:
    result = run(
        workflow(tool("vat", "calculate", {"expressions": {"value": ["${workflow_input.net}"]}}))
    )
    assert not result.success and "'workflow_input.net'" in result.error


@pytest.mark.parametrize(
    "entry, error",
    [
        ({}, "'x' must have exactly one of 'from' and 'value', not neither"),
        ({"optional": True}, "exactly one of 'from' and 'value', not neither"),
        ({"from": "aaa.output", "value": 1}, "exactly one of 'from' and 'value', not both"),
        ({"value": "${ghost.output.x}"}, "'x' references non-existent node 'ghost'"),
        ({"value": ["${bbb.output.x}"]}, "node 'bbb' which is not listed as a dependency"),
        ({"value": "${aaa.result}"}, "invalid template '${aaa.result}'"),
        ({"value": "${ aaa.output }"}, "invalid template '${ aaa.output }'"),
        ({"value": "${}"}, "invalid template '${}'"),
        ({"value": "a ${aaa.output"}, "invalid template '${aaa.output'"),
        ({"value": "${aaa.output.x} ${workflow_input.y} ${available.tools}"}, None),
        ({"value": "${bbb.output.x}", "optional": True}, None),
        ({"value": r"\${ghost.output.x}"}, None),
        ({"value": None}, None),
    ],
)
def test_validation(entry: Dict[str, Any], error: Optional[str]) -> None:
    nodes = [tool("aaa", "current_time", {}), tool("bbb", "current_time", {})]
    definition = workflow(*nodes, tool("ccc", "calculate", {"x": entry}, "aaa"))
    valid, errors = WorkflowValidator(SchemaLoader()).validate(definition)
    assert valid is (error is None), errors
    assert error is None or any(error in e for e in errors), errors


def test_templates_count_as_reads() -> None:
    entry = {"value": ["${a.output.x} ${available.models}"]}
    definition = workflow(tool("a", "current_time", {}), tool("c", "calculate", {"x": entry}))
    assert upstream_node_ids(definition["nodes"], "c") == ["a"]
    assert uses_available(definition, lambda source: {}) == {"models"}


def test_a_lesson_is_only_about_a_value_that_is_passed_on_as_it_is() -> None:
    schema = {"type": "object", "properties": {"x": {"type": "string", "minLength": 3}}}
    error = "'a' is too short (schema path: properties.x.minLength)"
    alone, text, fixed = {"value": "${a.output.y}"}, {"value": "${a.output.y}!"}, {"value": "a"}
    assert lesson_for_upstream(error, schema, {"x": alone}, "c")[0] == "a"  # type: ignore[index]
    assert lesson_for_upstream(error, schema, {"x": text}, "c") is None
    assert lesson_for_upstream(error, schema, {"x": fixed}, "c") is None
    assert lessons_from_edits({"x": text}, {"x": "old"}, {"x": "new"}) == []
    assert lesson_from_reason({"x": text, "f": fixed}, {"reason": "bad"}) == ("a", "bad")


# ------------------------------------------------------------ the workflow builder


def reading(step: Dict[str, Any], **sources: Dict[str, Any]) -> Dict[str, Any]:
    """An enriched subtask with these sources."""
    contract = step["input_contract"]
    contract["sources"] = {n: {**s, "description": n} for n, s in sources.items()}
    contract["schema"] = {
        "type": "object",
        "required": list(sources),
        "properties": {n: {} for n in sources},
    }
    return step


def build(
    enriched: List[Dict[str, Any]],
    tools: Dict[str, str],
    control_flow: Any = (),
    expressions: Any = (),
) -> Dict[str, Any]:
    """What the workflow builder makes of these scripted answers."""
    base = builder_responder(["RICE"])
    keys = ("subtask_id", "description", "operation_type", "estimated_complexity", "dependencies")

    def respond(node_id: str, generated: Any) -> Any:
        if node_id == "method_recommender":
            generated["recommendation"]["primary_method"] = "RICE"
            return generated
        generated = base(node_id, generated)
        if node_id == "decompose_task":
            planned = [{key: s[key] for key in keys} for s in enriched]
            for step in planned:
                step["tool"] = f"basic-tools/{tools[step['subtask_id']]}"
            generated["execution_plan"] = {"type": "dag", "subtasks": planned}
            if control_flow:
                generated["execution_plan"]["control_flow"] = control_flow
        elif node_id == "design_contracts":
            generated["enriched_subtasks"] = [
                {**step, "orchestration_hints": hints}
                for step in enriched
                for hints in [generated["enriched_subtasks"][0]["orchestration_hints"]]
            ]
            generated["control_flow"] = list(expressions)
        return generated

    engine = WorkflowEngine(
        default_model="gpt-4",
        llm_client=scripted_llm(get_workflow_builder_definition(), respond),
        mcp_servers={"basic-tools": build_server()},
    )
    result = engine.build(CLARIFIER_OUTPUT, available_models=MODELS)
    assert result.success, result.error
    assert result.output["validation"]["warnings"] == []
    return result.output["workflow_definition"]


def test_builds_add_19_percent_vat_to_the_amount() -> None:
    step = reading(
        subtask("add_vat", {}, {"results": {"type": "array"}}, final=True),
        expressions={"value": ["(${workflow_input.amount}) * 1.19"]},
    )
    definition = build([step], {"add_vat": "calculate"})
    [node] = definition["nodes"]
    assert node["node_type"] == "tool"
    assert node["input_mapping"] == {
        "expressions": {"value": ["(${workflow_input.amount}) * 1.19"]}
    }
    assert definition["workflow_input"]["schema"]["inline"]["required"] == ["amount"]
    result = run(definition, amount=100)
    assert result.success, result.error
    assert result.output["results"][0]["value"] == 119


def test_builds_convert_every_distance_then_add_them_up() -> None:
    enriched = [
        reading(subtask("convert", {}, {"value": NUMBER}), **CONVERT),
        reading(
            subtask("total", {}, {"sum": NUMBER}, final=True, dependencies=["each"]),
            numbers={"from": "each.output.results", "transform": "*.convert.value"},
        ),
    ]
    definition = build(
        enriched,
        {"convert": "convert_units", "total": "aggregate"},
        [control("each", "for_each", steps=["convert"])],
        [{"control_id": "each", "expression": "workflow_input.distances"}],
    )
    nodes = by_id(definition)
    assert [nodes[n]["node_type"] for n in ("convert", "total", "each")] == ["tool", "tool", "loop"]
    result = run(definition, distances=[1, 2.5])
    assert result.success, result.error
    assert result.output["sum"] == 3500


def test_the_assembler_follows_the_paths_in_templates() -> None:
    first = subtask("load", {"id": "workflow_input.id"}, {"amount": NUMBER}, inputs={"id": STRING})
    second = reading(
        subtask("tell", {}, {"text": STRING}, final=True),
        text={"value": "${load.output.amount} for ${workflow_input.name}"},
        note={"value": "${workflow_input.note}", "optional": True},
    )
    definition = assemble([first, second], [], {})
    assert by_id(definition)["tell"]["dependencies"] == ["load"]
    schema = definition["workflow_input"]["schema"]["inline"]
    assert schema["properties"] == {"id": STRING, "name": {}, "note": {}}
    assert schema["required"] == ["id", "name"]


def test_a_template_of_a_step_in_a_branch_is_optional() -> None:
    tell = reading(
        subtask("tell", {}, {"text": STRING}, final=True, dependencies=["check"]),
        text={"value": "Result: ${extra.output.note}"},
    )
    definition = assemble(
        [
            subtask("load", {"id": "workflow_input.id"}, {"ok": {"type": "boolean"}}),
            subtask("extra", {"id": "workflow_input.id"}, {"note": STRING}),
            tell,
        ],
        [control("check", "condition", branches=[branch("true", "extra")])],
        {"check": "load.output.ok"},
    )
    mapping = by_id(definition)["tell"]["input_mapping"]["text"]
    assert mapping == {"value": "Result: ${extra.output.note}", "optional": True}


def test_templates_and_transforms_of_control_flow_that_is_left_out() -> None:
    parts = [subtask(n, {"id": "workflow_input.id"}, {"same": STRING}) for n in ("one", "two")]
    reader = reading(
        subtask("tell", {}, {"text": STRING}, final=True, dependencies=["both"]),
        text={"value": "${both.output.same} ${workflow_input.name}"},
    )
    warnings: List[str] = []
    definition = assemble(
        [*parts, reader], [control("both", "merge", dependencies=["one", "two"])], {}, warnings
    )
    assert "both" in warnings[0]
    mapping = by_id(definition)["tell"]["input_mapping"]
    assert {field: entry["from"] for field, entry in mapping.items()} == {
        "one": "one.output",
        "two": "two.output",
        "workflow_input_name": "workflow_input.name",
    }

    total = reading(
        subtask("total", {}, {"sum": NUMBER}, final=True, dependencies=["each"]),
        numbers={"from": "each.output.results", "transform": "*.convert.value"},
    )
    convert = reading(
        subtask("convert", {}, {"value": NUMBER}), text={"value": "${each_current_item.output} km"}
    )
    definition = assemble(
        [convert, total], [control("each", "for_each", steps=["convert"])], {}, warnings := []
    )
    assert "each" in warnings[0]
    nodes = by_id(definition)
    assert nodes["convert"]["input_mapping"] == {"text": {"value": "${workflow_input} km"}}
    assert nodes["total"]["input_mapping"] == {"numbers": {"from": "convert.output"}}


def test_batches_declare_what_templates_read() -> None:
    steps = [
        {"subtask_id": s, "description": s, "dependencies": d} for s, d in (("a", []), ("b", ["a"]))
    ]
    plan = {"subtasks": steps}
    report = {"warnings": []}

    def answer(step: Dict[str, Any]) -> Dict[str, Any]:
        return {"workflow_id": "w", "enriched_subtasks": [step], "validation_report": report}

    known = join_contracts(None, answer(subtask("a", {}, {"x": NUMBER})), ["a"], plan)
    reader = reading(
        subtask("b", {}, {"z": NUMBER}),
        text={"value": "${a.output.y} of ${workflow_input.name}"},
        unit={"value": "km"},
    )
    joined = join_contracts(known, answer(reader), ["b"], plan)
    assert joined["known"]["outputs"]["a"]["properties"] == {"x": NUMBER, "y": {}}
    assert joined["known"]["workflow_input"] == {"name": {}}
    assert joined["enriched_subtasks"][1]["data_flow"]["input_from"] == "a, user"
