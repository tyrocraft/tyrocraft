"""Function nodes: deterministic Python steps, and the built-in assemble_workflow (#256)."""

import asyncio
from typing import Any, Dict, List

import pytest

from agent_framework.application.workflow_export import inline_references
from agent_framework.core.functions import (
    BUILTIN_FUNCTIONS,
    FunctionContext,
    FunctionError,
    assemble_workflow_function,
)
from agent_framework.core.workflow_engine import WorkflowEngine
from agent_framework.core.workflow_validator import WorkflowValidator
from agent_framework.dry_run import DryRunClient


def _schema(schema: Dict[str, Any]) -> Dict[str, Any]:
    return {"source_type": "inline", "inline": schema}


def _workflow(function: str, **config: Any) -> Dict[str, Any]:
    return {
        "workflow_id": "add",
        "workflow_name": "Add",
        "version": "1.0.0",
        "execution_strategy": "sequential",
        "workflow_input": {"schema": _schema({"type": "object"})},
        "workflow_output": {"schema": _schema({"type": "object"}), "source_nodes": ["add"]},
        "nodes": [
            {
                "node_id": "add",
                "node_type": "function",
                "dependencies": [],
                "input_mapping": {
                    "a": {"from": "workflow_input.a"},
                    "b": {"from": "workflow_input.b"},
                },
                "function_config": {"function": function, **config},
            }
        ],
    }


def _engine() -> WorkflowEngine:
    return WorkflowEngine(llm_client=DryRunClient())


def test_a_function_node_returns_the_function_result() -> None:
    seen: List[FunctionContext] = []

    def add(data: Dict[str, Any], context: FunctionContext) -> Dict[str, Any]:
        seen.append(context)
        return {"sum": data["a"] + data["b"]}

    engine = _engine()
    engine.register_function("add", add)
    result = engine.execute(_workflow("add"), {"a": 2, "b": 3}, run_id="r1")
    assert result.success, result.error
    assert result.output == {"sum": 5}
    assert seen[0].node_id == "add" and seen[0].run_id == "r1" and seen[0].workflow_id == "add"
    assert result.node_results["add"].metadata["function"] == "add"


def test_an_async_function() -> None:
    async def add(data: Dict[str, Any], context: FunctionContext) -> Dict[str, Any]:
        await asyncio.sleep(0)
        return {"sum": data["a"] + data["b"]}

    engine = _engine()
    engine.register_function("add", add)
    assert engine.execute(_workflow("add"), {"a": 1, "b": 1}).output == {"sum": 2}


def test_the_output_schema_is_checked() -> None:
    engine = _engine()
    engine.register_function("add", lambda data, context: {"sum": "five"})
    schema = _schema({"type": "object", "properties": {"sum": {"type": "integer"}}})
    result = engine.execute(_workflow("add", output_schema=schema), {"a": 2, "b": 3})
    assert not result.success and "output is invalid" in (result.error or "")


def test_an_unknown_function_is_a_validation_error() -> None:
    engine = _engine()
    valid, errors = engine.validate(_workflow("nope"))
    assert not valid
    assert errors == [
        "Node 'add' references unknown function 'nope' (register it with register_function)"
    ]
    assert engine.validate(_workflow("assemble_workflow"))[0]  # a built-in is known


def test_config_belongs_to_function_nodes_only() -> None:
    workflow = _workflow("add")
    node = workflow["nodes"][0]
    validator = WorkflowValidator()
    assert validator.validate_function_nodes(workflow) == (True, [])
    del node["function_config"]
    assert validator.validate_function_nodes(workflow)[1] == [
        "Function node 'add' is missing function_config"
    ]
    node.update(node_type="aggregator", function_config={"function": "add"})
    assert "is not a function node" in validator.validate_function_nodes(workflow)[1][0]


def test_a_function_error_keeps_its_output() -> None:
    def refuse(data: Dict[str, Any], context: FunctionContext) -> Dict[str, Any]:
        raise FunctionError("no", {"why": "because"})

    engine = _engine()
    engine.register_function("add", refuse)
    workflow = _workflow("add")
    workflow["nodes"][0]["error_handling"] = {"strategy": "fail"}
    result = engine.execute(workflow, {"a": 1, "b": 1})
    assert not result.success
    assert result.node_results["add"].output == {"why": "because"}
    assert result.node_results["add"].attempts in (0, 1)


def test_a_function_that_raises_stop_iteration_fails_its_node() -> None:
    """#462: the run used to hang on Python 3.11 and 3.12."""

    def first_match(data: Dict[str, Any], context: FunctionContext) -> Dict[str, Any]:
        return next(match for match in [] if match)

    engine = _engine()
    engine.register_function("first_match", first_match)
    run = engine.execute_async(_workflow("first_match"), {"a": 1, "b": 2})
    result = asyncio.run(asyncio.wait_for(run, 10))

    assert not result.success
    assert "Node 'add'" in str(result.error)
    assert "first_match raised StopIteration" in str(result.error)


def test_export_inlines_the_output_schema() -> None:
    workflow = _workflow(
        "add", output_schema={"source_type": "file", "file_path": "common/tools.json"}
    )
    exported = inline_references(workflow)
    config = exported["nodes"][0]["function_config"]
    assert config["output_schema"]["source_type"] == "inline"


class TestAssemble:
    def test_is_built_in(self) -> None:
        assert BUILTIN_FUNCTIONS["assemble_workflow"] is assemble_workflow_function

    def test_missing_building_blocks_fail(self) -> None:
        with pytest.raises(FunctionError, match="Workflow assembly failed"):
            assemble_workflow_function({}, FunctionContext(node_id="assemble"))


class TestCheckItems:
    def test_passes_the_results_on(self) -> None:
        for results in ([], [{"a": {"x": 1}}, {"a": {"x": 2}, "b": {"y": 1}}]):
            output = {"results": results}
            assert BUILTIN_FUNCTIONS["check_items"](output, FunctionContext("n")) == output

    @pytest.mark.parametrize("nothing", [None, {}])
    def test_fails_with_the_results_if_an_item_failed(self, nothing: Any) -> None:
        results = [{"a": {"x": 1}}, {"a": {"x": 1}, "b": nothing}]
        with pytest.raises(FunctionError, match="1 of 2 items failed") as failed:
            BUILTIN_FUNCTIONS["check_items"]({"results": results}, FunctionContext("n"))
        assert failed.value.output == {"results": results}
