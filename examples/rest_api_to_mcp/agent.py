#!/usr/bin/env python3
"""A workflow node that calls a REST API, converted to an MCP server from its OpenAPI spec.

1. ``api_server.py`` starts the shop's REST API (in a thread here; it could run anywhere).
2. ``mcp.json`` tells the engine to start ``openapi_to_mcp.py`` over stdio with the
   spec's URL and the API token (``${SHOP_OPENAPI_URL}``, ``${SHOP_API_TOKEN}``, read
   from the environment when the engine connects). Each API operation is a tool:
   ``get_orders_by_order_id`` and ``post_tickets``.
3. The node looks an order up, opens a ticket and answers. ``post_tickets`` is listed
   under ``side_effects``, so the engine asks the approval handler before calling it.

The model is a scripted stand-in (``../fake_llm.py``) unless ``OPENAI_BASE_URL`` and
``OPENAI_MODEL`` name an OpenAI-compatible server and the model it serves
(``OPENAI_API_KEY`` if it needs one); then the real model drives the same node.

Run it from the repository root (needs the openapi extra: pip install -e ".[openapi]"):

    python examples/rest_api_to_mcp/agent.py
"""

import copy
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List

from api_server import build_server
from openai import OpenAI

from agent_framework.core import WorkflowEngine, WorkflowStatusLogger

sys.path.insert(0, str(Path(__file__).parents[1]))  # the shared examples/fake_llm.py
from fake_llm import answer, scripted_llm, tool_call  # noqa: E402

MCP_CONFIG = Path(__file__).parent / "mcp.json"


def inline(schema: Any) -> Dict[str, Any]:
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
    "workflow_id": "order_support_rest_agent",
    "workflow_name": "Order support agent (REST API)",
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
                    "with get_orders_by_order_id, open a ticket with post_tickets so the team "
                    "follows up, then reply with the JSON object."
                ),
                "model_requirements": {
                    "required_capabilities": ["json_output", "function_calling"],
                    "reasoning_depth": "basic",
                    "selected_model": "local-model",
                },
                # Tool names as openapi_to_mcp.py --list prints them
                "tools": [
                    {"server": "shop", "tool": "get_orders_by_order_id"},
                    {"server": "shop", "tool": "post_tickets"},
                ],
                "max_tool_calls": 5,
            },
        }
    ],
}

# What the scripted model does, turn by turn. Tools are called as <server>__<tool>.
SCRIPT = [
    tool_call("shop__get_orders_by_order_id", order_id="A-1OO"),  # typo: letter O, not zero
    tool_call("shop__get_orders_by_order_id", order_id="A-100"),
    tool_call("shop__post_tickets", order_id="A-100", summary="Customer asked for status"),
    answer(
        {"reply": "Your order A-100 shipped with DHL and arrives in 2 days.", "ticket_id": "T-1"}
    ),
]


def approve(call: Dict[str, Any]) -> bool:
    """Approval handler for side-effecting tools: decide whether the call may run."""
    print(f"  approve? {call['server']}.{call['tool']}({json.dumps(call['arguments'])}) -> yes")
    return True


def llm_and_workflow() -> tuple[Any, Dict[str, Any]]:
    """A real model if OPENAI_BASE_URL and OPENAI_MODEL are set, else the scripted one."""
    base_url, model = os.environ.get("OPENAI_BASE_URL"), os.environ.get("OPENAI_MODEL")
    if not (base_url and model):
        return scripted_llm(*SCRIPT), WORKFLOW
    workflow = copy.deepcopy(WORKFLOW)
    workflow["nodes"][0]["agent_component"]["model_requirements"]["selected_model"] = model
    print(f"Model: {model} at {base_url}")
    client = OpenAI(base_url=base_url, api_key=os.environ.get("OPENAI_API_KEY", "not-needed"))
    return client, workflow


def main() -> None:
    # In a real setup the token comes from your secret store and the API runs elsewhere
    os.environ.setdefault("SHOP_API_TOKEN", "demo-token")
    tickets: List[str] = []
    api = build_server(0, os.environ["SHOP_API_TOKEN"], tickets)
    threading.Thread(target=api.serve_forever, daemon=True).start()
    os.environ["SHOP_OPENAPI_URL"] = f"http://127.0.0.1:{api.server_port}/openapi.json"
    print(f"REST API with its OpenAPI spec at {os.environ['SHOP_OPENAPI_URL']}")

    llm, workflow = llm_and_workflow()
    status = WorkflowStatusLogger()
    engine = WorkflowEngine(
        llm_client=llm,
        mcp_servers=MCP_CONFIG,  # starts openapi_to_mcp.py over stdio
        tool_approval_handler=approve,
        status_logger=status,
    )

    print(f"Running the workflow with the servers in {MCP_CONFIG.name}:")
    result = engine.execute(workflow, {"question": "Where is my order A-100?"})
    api.shutdown()

    print(f"\nSuccess: {result.success}")
    print(f"Output: {json.dumps(result.output)}")
    print(f"Tickets opened through the REST API: {tickets}")
    print("Tool calls logged (metadata only, never arguments or results):")
    for call in status.get_tool_calls(result.metadata["run_id"]):
        error = f" ({call.error_type})" if call.error_type else ""
        print(f"  {call.server}.{call.tool}: {call.status}{error}")
    if not result.success:
        raise SystemExit(f"Workflow failed: {result.error}")


if __name__ == "__main__":
    main()
