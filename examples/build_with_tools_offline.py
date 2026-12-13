#!/usr/bin/env python3
"""``engine.build()`` with MCP servers: the builder chooses each subtask's tools.

``build()`` turns a task description into a workflow. Here the engine has the
shop MCP server (``shop_server.py``), so the builder lists its tools and, for each
subtask, a tool selector step chooses the tools the subtask may call:

- the order lookup subtask gets ``get_order``; the reply subtask gets none
- the subtask with tools needs a model with ``function_calling``
- ``open_ticket`` has side effects: choosing it would also need an approval handler

The builder's steps are LLM calls. Here a scripted stand-in plays them, so the
plan is fixed and visible (``BUILDER_ANSWERS``); with a real model the same steps
decide it themselves. The built workflow is then run, with a stand-in that calls
``get_order`` before answering, so the whole path runs without a model.

    python examples/build_with_tools_offline.py
"""

import copy
import json
from typing import Any, Dict, List, Optional

from fake_llm import (
    answer,
    completion,
    full_instance,
    request_input,
    schema_llm,
    tool_call,
    tool_results,
)
from shop_server import build_server

from agent_framework.core import WorkflowEngine

# What the task clarifier would produce (see task_clarifier_output_schema.json)
TASK: Dict[str, Any] = {
    "task_specification": {
        "task_name": "Order Status Replies",
        "task_description": (
            "Answer customer questions about their orders: look the order up in the shop "
            "system and write a short, friendly reply with its shipping status."
        ),
        "end_to_end_flow": {
            "input": {
                "source": "Support inbox",
                "format": "JSON",
                "description": "A customer's question mentioning an order id",
            },
            "processing": {
                "operations": ["Look up the order", "Write the reply"],
                "complexity_estimate": "simple",
            },
            "output": {
                "destination": "Support inbox",
                "format": "JSON",
                "description": "The reply to send",
                "success_criteria": "The reply states the order's real shipping status",
            },
        },
        "context": {
            "domain": "customer support",
            "audience": "Customers",
            "tone": "friendly",
            "constraints": {"accuracy_requirements": "high", "other": []},
        },
        "clarification_history": [
            {"question": "Where does order data come from?", "answer": "The shop system"}
        ],
    },
    "readiness_assessment": {"is_complete": True, "completeness_score": 90, "confidence": "high"},
    "metadata": {
        "conversation_turns": 1,
        "clarification_timestamp": "2026-01-01T00:00:00Z",
        "clarifier_version": "1.0",
        "total_clarification_time": {"value": 30, "unit": "seconds"},
    },
}

# The models the built workflow may use: only one can call tools
MODELS = [
    {
        "model_id": "local-tool-caller",
        "model_name": "local-tool-caller",
        "provider": "local",
        "capabilities": ["reasoning", "json_output", "function_calling"],
        "context_window": 128000,
        "max_tokens_limit": 16000,
    },
    {
        "model_id": "local-small",
        "model_name": "local-small",
        "provider": "local",
        "capabilities": ["json_output", "instruction_following"],
        "context_window": 32000,
        "max_tokens_limit": 4000,
    },
]

QUESTION_SCHEMA = {
    "type": "object",
    "required": ["question"],
    "properties": {"question": {"type": "string"}},
}
STATUS_SCHEMA = {
    "type": "object",
    "required": ["order_id", "status"],
    "properties": {
        "order_id": {"type": "string"},
        "status": {"type": "string"},
        "eta_days": {"type": "integer"},
    },
}
REPLY_SCHEMA = {
    "type": "object",
    "required": ["reply"],
    "properties": {"reply": {"type": "string"}},
}

SUBTASKS = [
    {
        "subtask_id": "look_up_order",
        "description": "Find the order the customer asks about and get its shipping status",
        "operation_type": "extraction",
        "estimated_complexity": "simple",
        "dependencies": [],
        "inputs_description": "The customer's question",
        "outputs_description": "The order's id, status and expected delivery",
    },
    {
        "subtask_id": "write_reply",
        "description": "Write a short, friendly reply with the order's shipping status",
        "operation_type": "generation",
        "estimated_complexity": "simple",
        "dependencies": ["look_up_order"],
        "inputs_description": "The order status",
        "outputs_description": "The reply text",
    },
]


def enriched_subtask(index: int) -> Dict[str, Any]:
    """A subtask with the data contracts the designer step adds."""
    subtask = copy.deepcopy(SUBTASKS[index])
    first = index == 0
    subtask.update(
        {
            "position_in_workflow": {
                "step_number": index + 1,
                "total_steps": 2,
                "is_final_step": not first,
            },
            "data_flow": {
                "input_from": "user" if first else "look_up_order",
                "expected_input_format": "JSON",
                "output_to": "write_reply" if first else "final",
                "required_output_format": "JSON",
            },
            "orchestration_hints": {
                "can_fail_gracefully": False,
                "critical_for_success": True,
                "parallel_candidate": False,
            },
            "input_contract": {
                "sources": (
                    {"question": {"from": "workflow_input.question", "description": "Question"}}
                    if first
                    else {"order": {"from": "look_up_order.output", "description": "Status"}}
                ),
                "schema": (
                    QUESTION_SCHEMA
                    if first
                    else {
                        "type": "object",
                        "required": ["order"],
                        "properties": {"order": STATUS_SCHEMA},
                    }
                ),
            },
            "output_contract": {
                "schema": STATUS_SCHEMA if first else REPLY_SCHEMA,
                "consumed_by": ["write_reply"] if first else [],
                "is_final_output": not first,
            },
        }
    )
    return subtask


# The decisions of each builder step, per subtask
BUILDER_ANSWERS = {
    "method": {"look_up_order": "ReAct", "write_reply": "RTF"},
    "tools": {"look_up_order": ["shop/get_order"], "write_reply": []},
    "model": {"look_up_order": "local-tool-caller", "write_reply": "local-small"},
}


def subtask_of(request: Dict[str, Any]) -> str:
    """The subtask a per-subtask builder step is working on."""
    data = request_input(request)
    for key in ("subtask_specification", "subtask"):
        if isinstance(data.get(key), dict):
            return str(data[key]["subtask_id"])
    return str(data["subtask_id"])


def builder_answer(step: str, request: Dict[str, Any], generated: Any) -> Any:
    """Patch a complete placeholder answer with this step's decisions."""
    if step == "Task Decomposer":
        generated["execution_plan"] = {"type": "sequential", "subtasks": SUBTASKS}
    elif step == "Data Contract Designer":
        enriched = [enriched_subtask(0), enriched_subtask(1)]
        generated["enriched_subtasks"] = enriched
        generated["data_contracts"] = [
            {key: s[key] for key in ("subtask_id", "input_contract", "output_contract")}
            for s in enriched
        ]
    elif step == "Prompt Method Recommender":
        generated["recommendation"]["primary_method"] = BUILDER_ANSWERS["method"][
            subtask_of(request)
        ]
    elif step == "Tool Selector":
        tools = BUILDER_ANSWERS["tools"][subtask_of(request)]
        generated["selected_tools"] = [
            {"tool_id": tool, "purpose": "Look up the order's status"} for tool in tools
        ]
        if tools:
            generated["max_tool_calls"] = 3
        else:
            generated.pop("max_tool_calls", None)
    elif step.endswith("Prompt Builder"):
        generated["orchestration"]["quality_requirements"]["error_handling"] = {
            "strategy": "retry",
            "max_retries": 2,
        }
    elif step == "Model Recommender":
        model = BUILDER_ANSWERS["model"][subtask_of(request)]
        generated["recommendation"]["selected_model"]["model_id"] = model
        generated["metadata"]["alternative_models"] = []
    return generated


def builder_llm() -> Any:
    """Plays each builder step, recognised by the first line of its system prompt."""
    client = schema_llm()
    steps: List[str] = []

    def create(**request: Any) -> Any:
        first_line = request["messages"][0]["content"].split("\n", 1)[0]
        step = first_line.lstrip("# ").removesuffix(" System Prompt")
        steps.append(step)
        schema = request["response_format"]["json_schema"]["schema"]
        return completion(answer(builder_answer(step, request, full_instance(schema))))

    client.chat.completions.create.side_effect = create
    client.steps = steps
    return client


def run_llm() -> Any:
    """For the built workflow: a node with tools calls get_order once, then answers."""
    client = schema_llm()
    placeholder = client.chat.completions.create.side_effect

    def create(**request: Any) -> Any:
        if request.get("tools") and not tool_results(request):
            print("  model  -> calls shop__get_order", flush=True)
            return completion(tool_call("shop__get_order", order_id="A-100"))
        if request.get("tools"):
            order = json.loads(tool_results(request)[0])
            print(f"  tool   -> {json.dumps(order)}", flush=True)
            return completion(answer({"order_id": "A-100", **order}))
        return placeholder(**request)

    client.chat.completions.create.side_effect = create
    return client


def summarize(definition: Dict[str, Any], validation: Optional[Dict[str, Any]]) -> None:
    print(f"Built workflow '{definition['workflow_id']}' (valid: {validation})")
    for node in definition["nodes"]:
        component = node["agent_component"]
        requirements = component["model_requirements"]
        tools = [f"{t['server']}/{t['tool']}" for t in component.get("tools", [])]
        print(f"  {node['node_id']} (after {node['dependencies'] or 'workflow input'})")
        print(f"    model: {requirements.get('selected_model')}")
        print(f"    tools: {tools or 'none'}, max_tool_calls: {component.get('max_tool_calls')}")
        needs = "function_calling" in requirements.get("required_capabilities", [])
        print(f"    requires function_calling: {needs}")


def main() -> None:
    tickets: List[str] = []
    servers = {"shop": {"server": build_server(tickets), "side_effects": ["open_ticket"]}}

    llm = builder_llm()
    builder = WorkflowEngine(llm_client=llm, mcp_servers=servers, default_model="local-model")
    print("Building (the stand-in plays each builder step)...")
    result = builder.build(TASK, available_models=MODELS)
    print(f"Builder steps called: {', '.join(dict.fromkeys(llm.steps))}")
    if not result.success:
        raise SystemExit(f"Build failed: {result.error}")
    definition = result.output["workflow_definition"]
    summarize(definition, result.output["validation"])

    print("\nRunning the built workflow:")
    engine = WorkflowEngine(llm_client=run_llm(), mcp_servers=servers)
    run = engine.execute(definition, {"question": "Where is my order A-100?"})
    print(f"Success: {run.success}")
    print(f"look_up_order output: {json.dumps(run.node_results['look_up_order'].output)}")
    if not run.success:
        raise SystemExit(f"Run failed: {run.error}")


if __name__ == "__main__":
    main()
