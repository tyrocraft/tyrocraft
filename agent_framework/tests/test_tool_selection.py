"""WorkflowEngine.build() with MCP tools: the tool selector chooses each subtask's tools."""

from typing import Any, Callable, Dict, List, Optional
from unittest.mock import Mock

import pytest
from openai import OpenAI

from agent_framework.core import WorkflowEngine, availability, get_workflow_builder_definition
from agent_framework.core.workflow_exceptions import WorkflowError
from agent_framework.tests.mcp_test_server import build_server
from agent_framework.tests.test_workflow_build import (
    CLARIFIER_OUTPUT,
    builder_responder,
    by_subtask,
    scripted_llm,
    subtask_index,
)

#: One model that can call tools, one that cannot
MODELS = [
    {
        "model_id": "tool-caller",
        "model_name": "tool-caller",
        "provider": "local",
        "capabilities": ["reasoning", "json_output", "function_calling"],
        "context_window": 128000,
        "max_tokens_limit": 16000,
    },
    {
        "model_id": "no-tools",
        "model_name": "no-tools",
        "provider": "local",
        "capabilities": ["reasoning", "json_output"],
        "context_window": 128000,
        "max_tokens_limit": 16000,
    },
]

SELECTOR_PROMPT = "Tool Selection Specialist"


def approve(context: Dict[str, Any]) -> bool:
    """Approval handler referenced by module path."""
    return True


@pytest.fixture
def notes() -> List[str]:
    return []


def _engine(notes: List[str], **kwargs: Any) -> Callable[[Callable[[str, Any], Any]], Any]:
    """Build with an in-process MCP server 'calc' (write_note has side effects)."""

    def build(respond: Callable[[str, Any], Any]) -> Any:
        client = scripted_llm(get_workflow_builder_definition(), respond)
        engine = WorkflowEngine(
            default_model="gpt-4",
            llm_client=client,
            mcp_servers={"calc": {"server": build_server(notes), "side_effects": ["write_note"]}},
            **kwargs,
        )
        result = engine.build(CLARIFIER_OUTPUT, available_models=MODELS)
        return result, client

    return build


def _responder(
    selections: List[Any], model: str = "tool-caller", max_tool_calls: Optional[int] = 4
) -> Callable[[str, Any], Any]:
    """Builder answers; the tool selector answers ``selections`` (lists of tool ids, see
    ``by_subtask``)."""
    selection = by_subtask(selections) if selections else None
    base = builder_responder(["RICE", "ReAct"])

    def respond(node_id: str, generated: Any) -> Any:
        generated = base(node_id, generated)
        if node_id == "tool_selector":
            assert selection is not None
            tool_ids = selection()
            generated["selected_tools"] = [
                {"tool_id": tool_id, "purpose": f"use {tool_id}"} for tool_id in tool_ids
            ]
            if tool_ids and max_tool_calls is not None:
                generated["max_tool_calls"] = max_tool_calls
            else:
                generated.pop("max_tool_calls", None)
        elif node_id == "model_recommender":
            generated["recommendation"]["selected_model"]["model_id"] = model
            generated["metadata"]["alternative_models"] = []
        return generated

    return respond


def _prompts(client: Mock, marker: str) -> List[str]:
    texts = [
        "\n".join(m["content"] for m in call.kwargs["messages"])
        for call in client.chat.completions.create.call_args_list
    ]
    return [text for text in texts if marker in text]


def _nodes(result: Any) -> Dict[str, Dict[str, Any]]:
    return {n["node_id"]: n for n in result.output["workflow_definition"]["nodes"]}


class TestToolSelection:
    def test_selected_tools_become_node_tools(self, notes: List[str]) -> None:
        result, client = _engine(notes)(_responder([["calc/lookup", "calc/add"], []]))
        assert result.success, result.error

        nodes = _nodes(result)
        first, second = nodes["extract_pain_points"], nodes["write_presentation"]
        component = first["agent_component"]
        assert component["tools"] == [
            {"server": "calc", "tool": "lookup"},
            {"server": "calc", "tool": "add"},
        ]
        assert component["max_tool_calls"] == 4
        assert "function_calling" in component["model_requirements"]["required_capabilities"]
        assert "tools" not in second["agent_component"]
        assert (
            "function_calling"
            not in (second["agent_component"]["model_requirements"]["required_capabilities"])
        )
        # The built workflow is valid, tools included
        assert result.output["validation"] == {"is_valid": True, "errors": [], "warnings": []}

    def test_selector_sees_every_discovered_tool(self, notes: List[str]) -> None:
        result, client = _engine(notes)(_responder([[], []]))
        assert result.success, result.error
        prompts = _prompts(client, SELECTOR_PROMPT)
        assert len(prompts) == 2  # one per subtask
        for tool_id in ("calc/add", "calc/lookup", "calc/write_note", "calc/crash"):
            assert tool_id in prompts[0]
        assert "side_effects" in prompts[0]

    def test_later_steps_receive_the_selection(self, notes: List[str]) -> None:
        result, client = _engine(notes)(_responder([["calc/lookup"], []]))
        assert result.success, result.error
        recommender = _prompts(client, "Model Selection Specialist")
        assert {subtask_index(p): "calc/lookup" in p for p in recommender} == {0: True, 1: False}
        builder_prompts = _prompts(client, "Tools of the Subtask's Agent")
        assert any("use calc/lookup" in p for p in builder_prompts)

    def test_invented_tool_is_corrected(self, notes: List[str]) -> None:
        result, client = _engine(notes)(_responder([["calc/teleport"], ["calc/lookup"], []]))
        assert result.success, result.error
        assert _nodes(result)["extract_pain_points"]["agent_component"]["tools"] == [
            {"server": "calc", "tool": "lookup"}
        ]

    def test_no_tools_without_max_tool_calls(self, notes: List[str]) -> None:
        result, _ = _engine(notes)(_responder([["calc/add"], []], max_tool_calls=None))
        assert result.success, result.error
        assert "max_tool_calls" not in _nodes(result)["extract_pain_points"]["agent_component"]


class TestBuildChecks:
    def test_side_effect_tool_needs_an_approval_handler(self, notes: List[str]) -> None:
        result, _ = _engine(notes)(_responder([["calc/write_note"], []]))
        assert not result.success
        assert "no tool_approval_handler" in result.error
        assert result.output["validation"]["is_valid"] is False

    def test_side_effect_tool_with_handler(self, notes: List[str]) -> None:
        result, _ = _engine(notes, tool_approval_handler=f"{__name__}.approve")(
            _responder([["calc/write_note"], []])
        )
        assert result.success, result.error

    def test_tools_need_a_function_calling_model(self, notes: List[str]) -> None:
        result, _ = _engine(notes)(_responder([["calc/add"], []], model="no-tools"))
        assert not result.success
        assert "lacks the function_calling capability" in result.error

    def test_unreachable_server_fails_before_building(self) -> None:
        client = Mock(spec=OpenAI)
        engine = WorkflowEngine(
            default_model="gpt-4",
            llm_client=client,
            mcp_servers={"broken": {"command": "af-no-such-mcp-server"}},
        )
        with pytest.raises(WorkflowError, match="Cannot discover the MCP tools"):
            engine.build(CLARIFIER_OUTPUT, available_models=MODELS)
        client.chat.completions.create.assert_not_called()

    def test_too_many_tools(self, notes: List[str], monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(availability, "MAX_TOOLS", 3)
        engine = WorkflowEngine(
            default_model="gpt-4",
            llm_client=Mock(spec=OpenAI),
            mcp_servers={"calc": build_server(notes)},
        )
        with pytest.raises(WorkflowError, match="a run takes at most 3"):
            engine.build(CLARIFIER_OUTPUT, available_models=MODELS)


class TestWithoutTools:
    def test_selector_is_skipped(self) -> None:
        client = scripted_llm(get_workflow_builder_definition(), _responder([]))
        result = WorkflowEngine(default_model="gpt-4", llm_client=client).build(
            CLARIFIER_OUTPUT, available_models=MODELS
        )
        assert result.success, result.error
        assert _prompts(client, SELECTOR_PROMPT) == []
        assert all("tools" not in n["agent_component"] for n in _nodes(result).values())

    def test_bundled_definition_runs_without_tools(self) -> None:
        """#275: the bundled builder, executed directly with no tools, skips the selector."""
        definition = get_workflow_builder_definition()
        client = scripted_llm(definition, _responder([]))
        result = WorkflowEngine(default_model="gpt-4", llm_client=client).execute(
            definition,
            {"task_clarifier_output": CLARIFIER_OUTPUT},
            available={"models": MODELS, "tools": []},
        )
        assert result.success, result.error
        assert _prompts(client, SELECTOR_PROMPT) == []
        assert result.output["validation"] == {"is_valid": True, "errors": [], "warnings": []}

    def test_selector_is_skipped_without_a_model_that_can_call_tools(
        self, notes: List[str]
    ) -> None:
        client = scripted_llm(get_workflow_builder_definition(), _responder([], model="no-tools"))
        engine = WorkflowEngine(
            default_model="gpt-4", llm_client=client, mcp_servers={"calc": build_server(notes)}
        )
        result = engine.build(CLARIFIER_OUTPUT, available_models=MODELS[1:])
        assert result.success, result.error
        assert _prompts(client, SELECTOR_PROMPT) == []
        assert result.output["validation"] == {"is_valid": True, "errors": [], "warnings": []}
        # Steps that are one tool call need no such model: the decomposer sees the tools
        assert any("calc/lookup" in prompt for prompt in _prompts(client, "available_tools"))

    def test_bundled_definition_has_the_selector(self) -> None:
        definition = get_workflow_builder_definition()
        loop = next(n for n in definition["nodes"] if n["node_id"] == "subtask_processing")
        body = loop["loop_config"]["loop_body"]
        assert body.index("method_recommender") < body.index("select_tools_if_available")
        assert body.index("select_tools_if_available") < body.index("route_to_prompt_builder")
        gate = next(n for n in definition["nodes"] if n["node_id"] == "select_tools_if_available")
        assert gate["conditional_config"] == {
            "condition": "plan.output.agent_tools",
            "if_true": "tool_selector",
        }


class TestDirectToolCalls:
    """A subtask that the plan makes one call of a tool (#496)."""

    def _build(
        self,
        notes: List[str],
        tool_id: str,
        sources: Dict[str, str],
        output: Dict[str, Any],
        **kwargs: Any,
    ) -> Any:
        base = _responder([[], []])

        def respond(node_id: str, generated: Any) -> Any:
            generated = base(node_id, generated)
            if node_id == "decompose_task":
                first, *others = generated["execution_plan"]["subtasks"]
                generated["execution_plan"]["subtasks"] = [{**first, "tool": tool_id}, *others]
            elif node_id == "design_contracts":
                first, second = generated["enriched_subtasks"]
                first["input_contract"] = {
                    "sources": {
                        name: {"from": path, "description": f"The {name}"}
                        for name, path in sources.items()
                    },
                    "schema": {"type": "object", "required": list(sources), "properties": {}},
                }
                first["output_contract"]["schema"] = {"type": "object", "properties": output}
                source = {"from": "extract_pain_points.output", "description": "The result"}
                second["input_contract"] = {
                    "sources": {"data": source},
                    "schema": {"type": "object", "properties": {"data": {"type": "object"}}},
                }
            return generated

        result, client = _engine(notes, **kwargs)(respond)
        return result, client

    def test_becomes_a_tool_node(self, notes: List[str]) -> None:
        sources = {"a": "workflow_input.a", "b": "workflow_input.b"}
        result, client = self._build(notes, "calc/add", sources, {"result": {"type": "integer"}})
        assert result.success, result.error
        assert result.output["validation"]["warnings"] == []
        node = _nodes(result)["extract_pain_points"]
        assert node["node_type"] == "tool" and "agent_component" not in node
        assert node["tool_config"]["server"] == "calc" and node["tool_config"]["tool"] == "add"
        assert node["input_mapping"] == {n: {"from": p} for n, p in sources.items()}
        # Its output is what the server declares, so the node runs
        definition = result.output["workflow_definition"]
        definition["nodes"] = [{**node, "output_mapping": {"is_workflow_output": True}}]
        definition["workflow_output"]["source_nodes"] = ["extract_pain_points"]
        definition["workflow_output"]["schema"]["inline"] = {"type": "object"}
        engine = WorkflowEngine(
            default_model="gpt-4",
            llm_client=Mock(spec=OpenAI),
            mcp_servers={"calc": build_server([])},
        )
        run = engine.execute(definition, {"a": 2, "b": 3})
        assert run.success and run.output == {"result": 5}, run.error

    def test_the_planning_steps_see_the_tools(self, notes: List[str]) -> None:
        _, client = self._build(notes, "calc/add", {"a": "workflow_input.a"}, {})
        for heading in ("# Task Decomposer", "# Data Contract Designer"):
            prompt = _prompts(client, heading)[0].rsplit("```json", 1)[1]
            assert "calc/lookup" in prompt and "required_parameters" in prompt

    @pytest.mark.parametrize(
        "sources,output,reason",
        [
            (["a", "b", "c"], {}, "it has no parameters ['c']"),
            (["a"], {}, "nothing in the workflow always gives its parameters ['b']"),
            (["a", "b"], {"sum": {}}, "doesn't declare the output field 'sum'"),
            (["a", "b"], {"result": {"type": "string"}}, "is of type integer, not string"),
        ],
    )
    def test_contracts_that_do_not_fit_leave_a_task(
        self, notes: List[str], sources: List[str], output: Dict[str, Any], reason: str
    ) -> None:
        paths = {name: f"workflow_input.{name}" for name in sources}
        result, _ = self._build(notes, "calc/add", paths, output)
        assert result.success, result.error
        assert _nodes(result)["extract_pain_points"]["node_type"] == "task"
        (warning,) = result.output["validation"]["warnings"]
        assert reason in warning

    def test_a_side_effect_needs_approval_and_is_not_repeated(self, notes: List[str]) -> None:
        text = {"text": "workflow_input.text"}
        result, _ = self._build(notes, "calc/write_note", text, {})
        assert not result.success and "no tool_approval_handler" in result.error
        result, _ = self._build(
            notes, "calc/write_note", text, {}, tool_approval_handler=f"{__name__}.approve"
        )
        assert result.success, result.error
        node = _nodes(result)["extract_pain_points"]
        assert node["node_type"] == "tool" and node["error_handling"] == {"strategy": "fail"}
        assert notes == []

    def test_an_invented_tool_is_corrected(self, notes: List[str]) -> None:
        result, _ = self._build(notes, "calc/teleport", {"a": "workflow_input.a"}, {})
        assert not result.success and "calc/teleport" in result.error
