"""Tests for tool nodes: one MCP tool call without a model."""

import json
from typing import Any, Dict, List, Optional

import pytest

pytest.importorskip("mcp")

from agent_framework.core import WorkflowEngine, WorkflowStatusLogger  # noqa: E402
from agent_framework.core.mcp_tools import MAX_TOOL_RESULT_CHARS, ToolResult  # noqa: E402
from agent_framework.core.workflow_validator import WorkflowValidator  # noqa: E402
from agent_framework.dry_run import DryRunClient  # noqa: E402
from agent_framework.tests.mcp_test_server import build_server  # noqa: E402
from agent_framework.tests.records import plain  # noqa: E402
from agent_framework.tests.test_mcp_tools import ScriptedLLM, _workflow  # noqa: E402

PLAN = {
    "type": "object",
    "required": ["plan"],
    "properties": {"plan": {"enum": ["enterprise", "free"]}},
}


def _tool_node(tool: str, schema: Optional[Dict[str, Any]] = None, **values: Any) -> Dict[str, Any]:
    config: Dict[str, Any] = {"server": "calc", "tool": tool}
    if schema:
        config["output_schema"] = {"source_type": "inline", "inline": schema}
    return {
        "node_id": "call",
        "node_type": "tool",
        "dependencies": [],
        "tool_config": config,
        "input_mapping": {k: {"from": f"workflow_input.{k}"} for k in values},
        "output_mapping": {"is_workflow_output": True, "consumed_by": []},
    }


def _run(tool: str, schema: Any = None, llm: Any = None, **values: Any) -> Any:
    notes: List[str] = []
    options = values.pop("options", {})
    server = {"server": build_server(notes), "side_effects": ["write_note"]}
    engine = WorkflowEngine(
        default_model="gpt-4",
        llm_client=llm or ScriptedLLM().client,  # any request to it fails
        mcp_servers={"calc": server},
        **options,
    )
    result = engine.execute(_workflow(_tool_node(tool, schema, **values)), values)
    result.metadata["notes"] = notes
    return result


def test_the_result_is_the_output() -> None:
    status = WorkflowStatusLogger()
    result = _run("lookup", PLAN, key="acme", options={"status_logger": status})
    assert result.success, result.error
    assert result.output["plan"] == "enterprise"
    [call] = plain(status.get_tool_calls(result.metadata["run_id"]))
    assert (call["node_id"], call["tool"], call["status"]) == ("call", "lookup", "succeeded")
    [node] = plain(status.get_node_runs(result.metadata["run_id"]))
    assert (node["node_type"], node["status"]) == ("tool", "succeeded")


def test_other_values_are_wrapped_and_long_ones_not_cut() -> None:
    assert _run("add", a=2, b=3).output == {"result": 5}
    long = _run("long_text", chars=MAX_TOOL_RESULT_CHARS + 10).output["result"]
    assert len(long) == MAX_TOOL_RESULT_CHARS + 10


@pytest.mark.parametrize(
    "result, output",
    [
        (ToolResult('{"a": 1}', False), {"a": 1}),
        (ToolResult("[1]", False), {"result": [1]}),
        (ToolResult("plain", False), {"result": "plain"}),
        (ToolResult("cut", False, {"a": 1}), {"a": 1}),
    ],
)
def test_output_of_servers_without_structured_results(
    result: ToolResult, output: Dict[str, Any]
) -> None:
    assert result.output() == output


@pytest.mark.parametrize(
    "tool, schema, values, error",
    [
        ("lookup", None, {"key": "nope"}, "Tool 'calc/lookup' failed: "),
        ("lookup", PLAN, {"key": "globex"}, "Tool 'calc/lookup' output is invalid"),
        ("nope", None, {}, "has no tool 'nope'"),
        ("write_note", None, {"text": "x"}, "no tool_approval_handler"),
    ],
)
def test_failures_fail_the_node(tool: str, schema: Any, values: Any, error: str) -> None:
    result = _run(tool, schema, **values)
    assert not result.success and error in result.error


@pytest.mark.parametrize("approved", [True, False])
def test_side_effects_need_approval(approved: bool) -> None:
    asked: List[Any] = []

    def approve(context: Dict[str, Any]) -> Any:
        asked.append(context["arguments"])
        return approved, "not today"

    result = _run("write_note", text="x", options={"tool_approval_handler": approve})
    assert asked == [{"text": "x"}]
    assert result.success is approved
    assert result.metadata["notes"] == (["x"] if approved else [])
    if not approved:
        assert "was not approved. Reason: not today" in result.error


def test_a_denied_call_in_a_loop_is_not_asked_again() -> None:
    asked: List[Any] = []

    def deny(context: Dict[str, Any]) -> bool:
        asked.append(context["arguments"])
        return False

    engine = WorkflowEngine(
        default_model="gpt-4",
        llm_client=ScriptedLLM().client,
        mcp_servers={"calc": {"server": build_server([]), "side_effects": ["write_note"]}},
        tool_approval_handler=deny,
    )
    workflow = _workflow(_tool_node("write_note", text="x"))
    loop = {"condition_type": "count", "count": 1, "max_iterations": 1, "loop_body": ["call"]}
    workflow["nodes"].append(
        {"node_id": "repeat", "node_type": "loop", "dependencies": [], "loop_config": loop}
    )

    assert not engine.execute(workflow, {"text": "x"}).success
    assert asked == [{"text": "x"}]


def test_a_dry_run_calls_no_tool() -> None:
    assert _run("lookup", PLAN, DryRunClient(), key="nope").output == {"plan": "enterprise"}
    result = _run("write_note", None, DryRunClient(), text="x")
    assert result.success and result.metadata["notes"] == []


@pytest.mark.parametrize(
    "tool, schema, values, output",
    [
        ("add", None, {"a": 2, "b": 3}, {"result": 5}),
        ("lookup", PLAN, {"key": "nope"}, {"plan": "enterprise"}),  # the call fails: a placeholder
        ("add", PLAN, {"a": 2, "b": 3}, {"plan": "enterprise"}),  # so does its output's check
        ("write_note", None, {"text": "x"}, {}),  # it has side effects
    ],
)
def test_a_dry_run_calls_the_tools_of_a_server_that_allows_it(
    tool: str, schema: Any, values: Any, output: Any
) -> None:
    notes: List[str] = []
    server = {"server": build_server(notes), "side_effects": ["write_note"], "dry_run": True}
    engine = WorkflowEngine(llm_client=DryRunClient(), mcp_servers={"calc": server})
    result = engine.execute(_workflow(_tool_node(tool, schema, **values)), values)
    assert (result.success, result.output, notes) == (True, output, [])


def test_a_dry_run_goes_on_without_a_server_it_cannot_reach() -> None:
    server = {"command": "/no/such/tool", "dry_run": True}
    engine = WorkflowEngine(llm_client=DryRunClient(), mcp_servers={"calc": server})
    result = engine.execute(_workflow(_tool_node("lookup", PLAN, key="acme")), {"key": "acme"})
    assert result.output == {"plan": "enterprise"}


def test_validation() -> None:
    node = _tool_node("add")
    assert WorkflowValidator().validate(_workflow(node)) == (True, [])
    missing = {k: v for k, v in node.items() if k != "tool_config"}
    _, errors = WorkflowValidator().validate(_workflow(missing))
    assert errors == ["Tool node 'call' is missing tool_config"]
    wrong = {**node, "node_type": "function", "function_config": {"function": "f"}}
    _, errors = WorkflowValidator().validate(_workflow(wrong))
    assert errors == ["Node 'call' has a tool_config but is not a tool node"]
    engine = WorkflowEngine(default_model="gpt-4", llm_client=ScriptedLLM().client)
    result = engine.execute(_workflow(json.loads(json.dumps(node))), {})
    assert "server 'calc', which is not configured" in result.error
