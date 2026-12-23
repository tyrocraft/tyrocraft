#!/usr/bin/env python3
"""A run that waits for a person: the bundled reply_approval workflow.

A task drafts a reply (answered by a stand-in model), then the human node
``review_reply`` opens an escalation and the run waits, suspended. Here a
"reviewer" thread plays the person: it finds the open escalation in the
shared store, shows it, and edits the reply. Any application sharing the
store (another process, a bot, the Workflow Studio) could answer it the same
way, with ``EscalationStore.resolve``.

    python examples/approval_offline.py
"""

import json
import threading
import time
from pathlib import Path

from fake_llm import schema_llm

from agent_framework.core import WorkflowEngine, WorkflowStatusLogger
from agent_framework.core.escalations import EscalationStore
from agent_framework.core.nosql_engine import TinyDBEngine

WORKFLOW = (
    Path(__file__).resolve().parents[1]
    / "agent_framework"
    / "workflows"
    / "templates"
    / "reply_approval.json"
)


def reviewer(escalations: EscalationStore, status: WorkflowStatusLogger) -> None:
    """Wait for the open escalation, then edit the reply."""
    while not escalations.query(status="open"):
        time.sleep(0.05)
    escalation = escalations.query(status="open")[0]
    # The run is marked suspended just after its escalation opens
    while (run := status.get_run(escalation.run_id)) is None or run.status != "suspended":
        time.sleep(0.05)
    print(f"Run status while it waits: {run.status}")
    print(f"Escalation: {escalation.title} (node {escalation.node_id})")
    print(f"  context: {json.dumps(escalation.context)}")
    print(f"  actions: {', '.join(a.id for a in escalation.actions)}")
    escalations.claim(escalation.escalation_id, "alex")
    escalations.resolve(
        escalation.escalation_id,
        "edit",
        {"reply": "Sorry about that! A replacement for A-100 is on its way."},
        responder="alex",
    )
    print("alex chose 'edit'")


def main() -> None:
    workflow = json.loads(WORKFLOW.read_text(encoding="utf-8"))
    store = TinyDBEngine(":memory:")  # use a file to share it with other processes
    escalations = EscalationStore(store, poll_seconds=0.1)
    status = WorkflowStatusLogger(store=store)
    engine = WorkflowEngine(
        llm_client=schema_llm(),
        default_model="local-model",
        status_logger=status,
        escalations=escalations,
    )
    threading.Thread(target=reviewer, args=(escalations, status), daemon=True).start()

    result = engine.execute(workflow, workflow["workflow_input"]["examples"][0])

    print(f"Success: {result.success}")
    print(f"Output: {json.dumps(result.output)}")
    escalation_id = escalations.query()[0].escalation_id
    history = [f"{e.event} ({e.by or 'engine'})" for e in escalations.events(escalation_id)]
    print(f"History: {', '.join(history)}")
    run = status.get_run(result.metadata["run_id"])
    print(f"Run status: {run.status if run else None}")


if __name__ == "__main__":
    main()
