#!/usr/bin/env python3
"""Three support tickets through ``support_ticket_triage``: each takes other branches.

The workflow classifies a ticket, then a switch node runs one handler for its
category (``billing``, ``technical``, anything else: ``handle_general``) and a
conditional node runs ``escalate`` if its urgency is 8 or more, else ``standard_sla``.
Only the selected branch nodes run; the others never call the model.

The classifier here is a few keyword rules standing in for the model, so each
ticket lands in a known branch; every other node gets a placeholder answer
(``fake_llm.schema_llm``).

    python examples/triage_branches.py
"""

import json
from typing import Any, Dict, List

from fake_llm import answer, completion, request_input, schema_llm
from run_workflow_offline import load_workflow, print_trace

from agent_framework.core import WorkflowEngine, WorkflowStatusLogger

TICKETS: List[Dict[str, Any]] = [
    {"ticket": "I was charged twice for my subscription this month.", "history": []},
    {
        "ticket": "The app crashes on start and our whole team is blocked. Urgent!",
        "history": ["It started after the update.", "Reinstalling did not help."],
    },
    {"ticket": "Do you offer a discount for nonprofits?", "history": []},
]

CLASSIFIER_PROMPT = "You triage customer support tickets."


def classify(ticket: str) -> Dict[str, Any]:
    """What the model would answer for the classify_ticket node."""
    text = ticket.lower()
    if any(word in text for word in ("charged", "refund", "invoice", "payment")):
        category = "billing"
    elif any(word in text for word in ("crash", "error", "bug", "login")):
        category = "technical"
    else:
        category = "general"
    urgent = any(word in text for word in ("urgent", "blocked", "outage"))
    return {"category": category, "urgency": 9 if urgent else 3}


def triage_llm() -> Any:
    """Classifies with ``classify``; answers every other node with a placeholder."""
    client = schema_llm()
    placeholder = client.chat.completions.create.side_effect

    def create(**request: Any) -> Any:
        if request["messages"][0]["content"].startswith(CLASSIFIER_PROMPT):
            return completion(answer(classify(request_input(request)["ticket"])))
        return placeholder(**request)

    client.chat.completions.create.side_effect = create
    return client


def main() -> None:
    workflow = load_workflow("support_ticket_triage")
    status = WorkflowStatusLogger()
    engine = WorkflowEngine(
        llm_client=triage_llm(), status_logger=status, default_model="local-model"
    )

    for number, workflow_input in enumerate(TICKETS, 1):
        result = engine.execute(workflow, workflow_input)
        run = status.get_run(result.metadata["run_id"])
        assert run is not None
        classification = result.node_results["classify_ticket"].output

        print(f"Ticket {number}: {workflow_input['ticket']}")
        print(f"  classified as {json.dumps(classification)}")
        branches = {
            node["parent_node_id"]: node["node_id"]
            for node in run["nodes"]
            if node["parent_node_id"] in ("route_by_category", "check_urgency")
        }
        print(f"  route_by_category ran {branches['route_by_category']}")
        print(f"  check_urgency ran {branches['check_urgency']}")
        print("  trace:")
        print_trace(run["nodes"], indent="    ", order=[n["node_id"] for n in workflow["nodes"]])
        print(f"  success: {result.success}\n")
        if not result.success:
            raise SystemExit(f"Workflow failed: {result.error}")


if __name__ == "__main__":
    main()
