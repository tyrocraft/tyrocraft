#!/usr/bin/env python3
"""A workflow without a model that calculates, asks a person and books.

The bundled ``expense_approval`` workflow converts trips to kilometres, calculates
the reimbursement and asks a person if it is over 100. This script adds the last
step: a tool node that books the amount with a tool that has side effects, of a
small MCP server in this file. The engine has no LLM client.

Such a tool needs an approval for every call. The person's *Approve* also approves
the booking (``approves``), so nobody is asked twice; ``unattended_tools`` lets
amounts below the limit be booked without asking anyone, e.g. in a scheduled run.

    python examples/expenses_without_model.py
"""

import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

from mcp.server.mcpserver import MCPServer

from agent_framework.basic_tools_server import build_server
from agent_framework.core import EscalationStore, TinyDBEngine, WorkflowEngine

WORKFLOW = (
    Path(__file__).resolve().parents[1]
    / "agent_framework"
    / "workflows"
    / "templates"
    / "expense_approval.json"
)


def ledger_server(booked: List[float]) -> MCPServer:
    """An MCP server whose one tool adds to ``booked``."""
    server = MCPServer("ledger", log_level="WARNING")

    @server.tool()
    def book(amount: float) -> Dict[str, float]:
        """Book an amount."""
        booked.append(amount)
        return {"booked": amount}

    return server


def with_booking(workflow: Dict[str, Any]) -> Dict[str, Any]:
    """The workflow with a step that books the reimbursement, which *Approve* approves too."""
    nodes = {node["node_id"]: node for node in workflow["nodes"]}
    nodes["approve"]["human_config"]["actions"][0]["approves"] = ["book"]
    workflow["nodes"].append(
        {
            "node_id": "book",
            "node_type": "tool",
            "dependencies": ["reimbursement", "check_limit"],
            "input_mapping": {"amount": {"from": "reimbursement.output.results.0.value"}},
            "tool_config": {"server": "ledger", "tool": "book"},
            "error_handling": {"strategy": "fail"},  # a failed booking may have been made
            "output_mapping": {"is_workflow_output": True, "workflow_output_field": "booking"},
        }
    )
    return workflow


def answer(escalations: EscalationStore, action: str, asked: List[str], done: Any) -> None:
    """A person who answers every question with ``action``."""
    while not done.is_set():
        for escalation in escalations.query(status="open"):
            asked.append(f"{escalation.title} ({escalation.kind})")
            escalations.resolve(escalation.escalation_id, action, responder="alex")
        time.sleep(0.05)


def run(title: str, kilometres: float, action: str, unattended: bool = False) -> None:
    booked: List[float] = []
    asked: List[str] = []
    escalations = EscalationStore(TinyDBEngine(":memory:"), poll_seconds=0.1)
    engine = WorkflowEngine(
        escalations=escalations,
        mcp_servers={
            "basic-tools": build_server(),
            "ledger": {"server": ledger_server(booked), "side_effects": ["book"]},
        },
        unattended_tools=["ledger/book"] if unattended else [],
    )
    workflow = with_booking(json.loads(WORKFLOW.read_text(encoding="utf-8")))
    trips = [{"distance": kilometres, "unit": "km"}]

    done = threading.Event()
    person = threading.Thread(target=answer, args=(escalations, action, asked, done), daemon=True)
    person.start()
    result = engine.execute(workflow, {"trips": trips, "rate_per_km": 0.3})
    done.set()
    person.join()

    print(f"{title}:")
    print(f"  asked: {', '.join(asked) or 'nobody'}")
    print(f"  booked: {booked}, success: {result.success}")


def main() -> None:
    run("Small amount", 100, "approve")
    run("Small amount, booking unattended", 100, "approve", unattended=True)
    run("Large amount, approved", 1000, "approve")
    run("Large amount, rejected", 1000, "reject")


if __name__ == "__main__":
    main()
