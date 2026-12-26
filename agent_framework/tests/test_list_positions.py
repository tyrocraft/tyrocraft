"""List positions in the paths of conditions, switches and loops (#536)."""

import copy
from typing import Any, Dict, List, Optional

import pytest

pytest.importorskip("mcp")

from mcp.server import MCPServer  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from agent_framework.basic_tools_server import build_server  # noqa: E402
from agent_framework.core import WorkflowEngine, get_workflow_builder_definition  # noqa: E402
from agent_framework.tests.test_build_without_model import HINTS, PLANNED, Build  # noqa: E402
from agent_framework.tests.test_control_flow import (  # noqa: E402
    NUMBER,
    STRING,
    Run,
    assemble,
    branch,
    by_id,
    control,
    subtask,
)
from agent_framework.tests.test_mappings import reading  # noqa: E402
from agent_framework.tests.test_workflow_build import (  # noqa: E402
    CLARIFIER_OUTPUT,
    MODELS,
    builder_responder,
    scripted_llm,
)

RESULT = {
    "type": "object",
    "properties": {
        "value": NUMBER,
        "kind": {"type": "string", "enum": ["a", "b"]},
        "list": {"type": "array", "items": NUMBER},
        "0": STRING,
    },
}
SRC = subtask(
    "src", {"text": "workflow_input.text"}, {"results": {"type": "array", "items": RESULT}}
)
USE = subtask("use", {"text": "workflow_input.text"}, {"id": STRING}, True, ["check"])
OUTPUT = {"results": [{"value": 150, "kind": "a", "list": [1, 2], "0": "zero"}]}


def plan(kind: str, when: str = "true") -> List[Dict[str, Any]]:
    inside = {"steps": ["use"]} if kind == "for_each" else {"branches": [branch(when, "use")]}
    return [control("check", kind, dependencies=["src"], **inside)]


def run(
    kind: str, expression: str, when: str = "true", written: Optional[Dict[str, str]] = None
) -> Run:
    """Build with the expression (and replace settings of its node), then run."""
    step = {**copy.deepcopy(USE), "dependencies": []}
    definition = assemble([copy.deepcopy(SRC), step], plan(kind, when), {"check": expression})
    node = by_id(definition)["check"]
    config = next(node[key] for key in node if key.endswith("_config"))
    config.update(written or {})
    return Run(definition, {"text": "x"}, {"src": OUTPUT, "use": {"id": "1"}})


# ------------------------------------------------------------ built and run


@pytest.mark.parametrize(
    "kind,expression,when,runs",
    [
        ("condition", "src.output.results.0.value > 100", "true", 1),
        ("condition", "src.output.results.0.value == 150", "true", 1),
        ("condition", "src.output.results.0.value > 200", "true", 0),
        ("condition", "src.output.results.0.0 == 'zero'", "true", 1),
        ("switch", "src.output.results.0.kind", "a", 1),
        ("switch", "src.output.results.0.kind", "b", 0),
        ("for_each", "src.output.results.0.list", "", 2),
    ],
)
def test_a_list_position_is_built_and_read(
    kind: str, expression: str, when: str, runs: int
) -> None:
    done = run(kind, expression, when)
    assert done.result.success, done.result.error
    assert done.ran.count("use") == runs


@pytest.mark.parametrize("path,runs", [("$.src.output.results[0].list", 2), ("$.src.no", 0)])
def test_a_loop_reads_a_jsonpath(path: str, runs: int) -> None:
    done = run("for_each", "src.output.results.0.list", written={"iterate_over": path})
    assert done.result.success, done.result.error
    assert done.ran.count("use") == runs


@pytest.mark.parametrize("path", ["src.output.results.7.value", "src.output.missing"])
def test_a_position_outside_the_list_is_like_a_missing_field(path: str) -> None:
    expression = "src.output.results.0.value == 150"
    done = run("condition", expression, written={"condition": f"{path} == 150"})
    assert done.result.success and done.ran == ["src"], done.result.error
    done = run("condition", expression, written={"condition": f"{path} > 100"})
    assert not done.result.success and "'NoneType' and 'int'" in str(done.result.error)


# ------------------------------------------------------------ checked against the contract


@pytest.mark.parametrize(
    "expression,reason",
    [
        ("$.src.output.results[*].value > 1", "not an expression"),
        ("$.src.output.results[?(@.value>1)].value", "not an expression"),
        ("$.src.output.results[0].total > 1", "no data contract has the field"),
        ("src.output.results.0.total > 1", "no data contract has the field"),
        ("src.output.results.value > 1", "no data contract has the field"),
        ("src.output.results.0.kind > 1", "is not a number"),
        ("src.output.results.0.kind == 'c'", "is never 'c'"),
        ("src.output.results.3.value > 1", "never has 4 items"),
    ],
)
def test_a_position_is_checked_against_the_items(expression: str, reason: str) -> None:
    source = copy.deepcopy(SRC)
    source["output_contract"]["schema"]["properties"]["results"]["maxItems"] = 3
    warnings: List[str] = []
    assemble([source, copy.deepcopy(USE)], plan("condition"), {"check": expression}, warnings)
    assert len(warnings) == 1 and reason in warnings[0]


@pytest.mark.parametrize(
    "kind,when,expression,built",
    [
        (
            "condition",
            "true",
            "$.src.output.results[0].value>100",
            "src.output.results.0.value > 100",
        ),
        (
            "condition",
            "true",
            "src.output.results[0]['value'] >= $.src.output.results[1].value",
            "src.output.results.0.value >= src.output.results.1.value",
        ),
        (
            "condition",
            "true",
            "$['src'].output.results[0].0 == '$.a[0]'",
            "src.output.results.0.0 == '$.a[0]'",
        ),
        ("switch", "a", "$.src.output.results[0].kind", "src.output.results.0.kind"),
        ("for_each", "", "$.src.output.results[0].list", "src.output.results.0.list"),
    ],
)
def test_a_simple_jsonpath_becomes_a_dot_path(
    kind: str, when: str, expression: str, built: str
) -> None:
    step = {**copy.deepcopy(USE), "dependencies": []}
    definition = assemble([copy.deepcopy(SRC), step], plan(kind, when), {"check": expression})
    node = by_id(definition)["check"]
    config = next(node[key] for key in node if key.endswith("_config"))
    assert built in config.values()
    assert node["dependencies"] == ["src"]


def test_the_list_must_have_the_position_that_is_read() -> None:
    expression = {"check": "src.output.results.1.value > 1"}
    nodes = by_id(assemble([copy.deepcopy(SRC), USE], plan("condition"), expression))
    schema = nodes["src"]["agent_component"]["output_schema"]["inline"]
    results = schema["properties"]["results"]
    assert results["minItems"] == 2 and results["items"]["required"] == ["value"]


# ------------------------------------------------------------ calculate, then decide

CALLING = [
    {**model, "capabilities": [*model["capabilities"], "function_calling"]} for model in MODELS
]
COST = reading(
    subtask("cost", {}, {"results": {"type": "array", "items": RESULT}}),
    expressions={"value": ["${workflow_input.price} * 3"]},
)
BOOK = reading(
    subtask("book", {}, {"booked": NUMBER}, final=True),
    amount={"from": "cost.output.results.0.value"},
)


class Booking(BaseModel):
    booked: float


class Bank:
    """The basic tools and a booking tool with a side effect, which is always approved."""

    def __init__(self) -> None:
        self.booked: List[float] = []
        server = MCPServer("bank")

        @server.tool()
        def book(amount: float) -> Booking:
            """Book an amount."""
            self.booked.append(amount)
            return Booking(booked=amount)

        self.servers = {
            "basic-tools": build_server(),
            "bank": {"server": server, "side_effects": ["book"]},
        }

    def engine(self, **kwargs: Any) -> WorkflowEngine:
        return WorkflowEngine(
            mcp_servers=self.servers, tool_approval_handler=lambda call: True, **kwargs
        )

    def build(self, expression: str, by_model: bool = False) -> Any:
        """Build "calculate the cost, book it if ..."; ``by_model``: a model books."""
        base = builder_responder(["RICE"])

        def respond(node_id: str, generated: Any) -> Any:
            if node_id == "method_recommender":
                generated["recommendation"]["primary_method"] = "RICE"
                return generated
            generated = base(node_id, generated)
            if node_id == "decompose_task":
                planned = [{key: s[key] for key in PLANNED} for s in (COST, BOOK)]
                planned[0]["tool"] = "basic-tools/calculate"
                if not by_model:
                    planned[1]["tool"] = "bank/book"
                generated["execution_plan"] = {
                    "type": "dag",
                    "subtasks": planned,
                    "control_flow": [
                        control("check", "condition", branches=[branch("true", "book")])
                    ],
                }
            elif node_id == "design_contracts":
                generated["enriched_subtasks"] = [
                    {**copy.deepcopy(s), "orchestration_hints": HINTS} for s in (COST, BOOK)
                ]
                generated["control_flow"] = [{"control_id": "check", "expression": expression}]
            elif node_id == "tool_selector":
                generated["selected_tools"] = [{"tool_id": "bank/book", "purpose": "It books"}]
            return generated

        llm = scripted_llm(get_workflow_builder_definition(), respond)
        engine = self.engine(default_model="gpt-4", llm_client=llm)
        return engine.build(CLARIFIER_OUTPUT, available_models=CALLING)


@pytest.mark.parametrize("price,booked", [(50, [150]), (10, [])])
def test_calculate_then_decide_without_a_model(price: int, booked: List[float]) -> None:
    bank = Bank()
    built = bank.build("cost.output.results.0.value > 100")
    assert built.success, built.error
    assert built.output["validation"]["warnings"] == []
    definition = built.output["workflow_definition"]
    assert {n["node_type"] for n in definition["nodes"]} == {"tool", "conditional"}
    result = bank.engine().execute(definition, {"price": price})
    assert result.success, result.error
    assert bank.booked == booked


@pytest.mark.parametrize("by_model", [False, True])
def test_a_side_effect_without_its_condition_fails_the_build(by_model: bool) -> None:
    built = Bank().build("cost.output.results.0.total > 100", by_model)
    assert not built.success
    validation = built.output["validation"]
    [error] = validation["errors"]
    assert "Step 'book' can call the side-effecting tools ['bank/book']" in error
    assert "no data contract has the field" in error and error in built.error
    assert validation["is_valid"] is False


def test_a_condition_left_out_around_harmless_tools_is_a_warning() -> None:
    more = {**copy.deepcopy(COST), "subtask_id": "more"}
    build = Build(
        [copy.deepcopy(COST), more],
        dict.fromkeys(("cost", "more"), "basic-tools/calculate"),
        [control("check", "condition", branches=[branch("true", "more")])],
        [{"control_id": "check", "expression": "cost.output.results.0.total > 100"}],
    )
    assert build.result.success, build.result.error
    assert "no data contract has the field" in build.result.output["validation"]["warnings"][0]
