#!/usr/bin/env python3
"""A workflow node that calls MCP tools, with no LLM server or network needed.

A support agent answers "Where is my order?" with the tools of an in-process MCP
server (``shop_server.py``). The model is a scripted stand-in (``fake_llm.py``),
so you can see every step of the tool loop:

1. It calls ``get_order`` with a mistyped id. The tool's error goes back to the
   model as the tool result instead of failing the node.
2. It retries with the right id.
3. It calls ``open_ticket``. That tool has side effects, so the engine asks the
   approval handler first.
4. It answers. The answer is validated against the node's output schema.

Run it from the repository root (needs the MCP extra: pip install -e ".[mcp]"):

    python examples/mcp_offline_agent.py
"""

import json
from typing import Any, Dict, List

from fake_llm import answer, scripted_llm, tool_call
from shop_server import build_server

from agent_framework.core import WorkflowEngine, WorkflowStatusLogger


def inline(schema: Dict[str, Any]) -> Dict[str, Any]:
    return {"source_type": "inline", "inline": schema}


INPUT_SCHEMA = {
    "type": "object",
    "required": ["question"],
    "properties": {"question": {"type": "string"}},
}
OUTPUT_SCHEMA = {
    "type": "object",
    "required": ["reply", "ticket_id"],
    "properties": {"reply": {"type": "string"}, "ticket_id": {"type": "string"}},
}

WORKFLOW: Dict[str, Any] = {
    "workflow_id": "order_support_agent",
    "workflow_name": "Order support agent",
    "version": "1.0.0",
    "execution_strategy": "single_task",
    "workflow_input": {"schema": inline(INPUT_SCHEMA)},
    "workflow_output": {"schema": inline(OUTPUT_SCHEMA)},
    "nodes": [
        {
            "node_id": "answer_customer",
            "node_type": "task",
            "dependencies": [],
            "input_mapping": {"question": {"from": "workflow_input.question"}},
            "output_mapping": {"is_workflow_output": True, "consumed_by": []},
            "agent_component": {
                "input_schema": inline(INPUT_SCHEMA),
                "output_schema": inline(OUTPUT_SCHEMA),
                "system_prompt": inline(
                    "You answer customers' questions about their orders. Look the order up "
                    "with get_order, open a ticket with open_ticket so the team follows up, "
                    "then reply with the JSON object."
                ),
                "model_requirements": {
                    "required_capabilities": ["json_output", "function_calling"],
                    "reasoning_depth": "basic",
                    # Without a model registry, name the model your server serves
                    "selected_model": "local-model",
                },
                # The workflow names servers and tools only; the engine knows the servers
                "tools": [
                    {"server": "shop", "tool": "get_order"},
                    {"server": "shop", "tool": "open_ticket"},
                ],
                "max_tool_calls": 5,
            },
        }
    ],
}

# What the model does, turn by turn. Tools are called as <server>__<tool>.
SCRIPT = [
    tool_call("shop__get_order", order_id="A-1OO"),  # typo: letter O instead of zero
    tool_call("shop__get_order", order_id="A-100"),
    tool_call("shop__open_ticket", order_id="A-100", summary="Customer asked for status"),
    answer(
        {"reply": "Your order A-100 shipped with DHL and arrives in 2 days.", "ticket_id": "T-1"}
    ),
]


def approve(call: Dict[str, Any]) -> bool:
    """Approval handler for side-effecting tools: decide whether the call may run."""
    print(f"  approve? {call['server']}.{call['tool']}({json.dumps(call['arguments'])}) -> yes")
    return True


def main() -> None:
    tickets: List[str] = []
    status = WorkflowStatusLogger()  # in-memory; records every run, node and tool call
    engine = WorkflowEngine(
        llm_client=scripted_llm(*SCRIPT),
        mcp_servers={"shop": {"server": build_server(tickets), "side_effects": ["open_ticket"]}},
        tool_approval_handler=approve,
        status_logger=status,
    )

    print("Running the workflow:")
    result = engine.execute(WORKFLOW, {"question": "Where is my order A-100?"})

    print(f"\nSuccess: {result.success}")
    print(f"Output: {json.dumps(result.output)}")
    print(f"Tickets opened on the server: {tickets}")
    print("Tool calls logged (metadata only, never arguments or results):")
    for call in status.get_tool_calls(result.metadata["run_id"]):
        error = f" ({call['error_type']})" if call["error_type"] else ""
        print(f"  {call['server']}.{call['tool']}: {call['status']}{error}")
    if not result.success:
        raise SystemExit(f"Workflow failed: {result.error}")


if __name__ == "__main__":
    main()
