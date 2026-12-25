#!/usr/bin/env python3
"""
Example usage of WorkflowEngine.build().

build() turns task clarifier output into an executable workflow definition:
the workflow builder meta-workflow decomposes the task, designs data contracts
and, per subtask, recommends a prompt method, builds the prompt and recommends
a model; the definition is then assembled from these results and validated.

Point OPENAI_BASE_URL / OPENAI_API_KEY at an OpenAI-compatible server
(vLLM, SGlang, ...) and OPENAI_MODEL at the model it serves to run it: the
builder's own steps run on that model (the engine's default_model). The model
recommender only chooses from real, available models: those in the model
registry at MODEL_REGISTRY_DB, if set, otherwise OPENAI_MODEL.
"""

import json
import os
from typing import Any, Dict, List, Optional

from openai import OpenAI

from agent_framework.core import WorkflowEngine

# Task clarifier output (see agent_framework/schemas/task_clarifier_output_schema.json).
# In a real scenario this comes from a task clarification conversation.
TASK_CLARIFIER_OUTPUT: Dict[str, Any] = {
    "task_specification": {
        "task_name": "Email Sentiment Analysis",
        "task_description": (
            "Analyze customer support emails for sentiment and urgency, then produce "
            "a prioritized list of emails that need a reply today."
        ),
        "end_to_end_flow": {
            "input": {
                "source": "Support mailbox export",
                "format": "JSON array of emails",
                "description": "Customer support emails with subject and body",
            },
            "processing": {
                "operations": [
                    "Classify the sentiment and urgency of each email",
                    "Prioritize the emails that need a reply today",
                ],
                "complexity_estimate": "moderate",
            },
            "output": {
                "destination": "Support team dashboard",
                "format": "JSON",
                "description": "Prioritized list of emails with sentiment and urgency",
                "success_criteria": "Every urgent negative email is in the list",
            },
        },
        "context": {
            "domain": "customer support",
            "audience": "Support team leads",
            "tone": "concise",
            "constraints": {"accuracy_requirements": "high", "other": ["Emails in any language"]},
        },
        "clarification_history": [
            {
                "question": "What should happen with the analysis results?",
                "answer": "We need a list of emails to answer first",
            }
        ],
    },
    "readiness_assessment": {"is_complete": True, "completeness_score": 90, "confidence": "high"},
    "metadata": {
        "conversation_turns": 2,
        "clarification_timestamp": "2026-01-03T00:00:00Z",
        "clarifier_version": "1.0",
        "total_clarification_time": {"value": 45, "unit": "seconds"},
    },
}


def create_engine() -> WorkflowEngine:
    """Create a WorkflowEngine backed by an OpenAI-compatible endpoint.

    Configure the endpoint with environment variables, e.g. for a local vLLM server:
        OPENAI_BASE_URL=http://localhost:8000/v1 OPENAI_API_KEY=dummy
        OPENAI_MODEL=Qwen/Qwen2.5-7B-Instruct
    """
    client = OpenAI(
        base_url=os.environ.get("OPENAI_BASE_URL", "http://localhost:8000/v1"),
        api_key=os.environ.get("OPENAI_API_KEY", "not-needed-for-local-servers"),
    )
    return WorkflowEngine(
        llm_client=client,
        model_registry_path=os.environ.get("MODEL_REGISTRY_DB"),
        # Nodes without a chosen model (here: the builder's own) run on this one
        default_model=os.environ["OPENAI_MODEL"],
    )


def available_models() -> Optional[List[Dict[str, Any]]]:
    """The models the built workflow may use.

    None means "every model in the engine's registry" (MODEL_REGISTRY_DB).
    Without a registry, the one model the server serves (OPENAI_MODEL).
    """
    if os.environ.get("MODEL_REGISTRY_DB"):
        return None
    model_id = os.environ["OPENAI_MODEL"]
    return [
        {
            "model_id": model_id,
            "model_name": model_id,
            "provider": "openai-compatible",
            "capabilities": ["reasoning", "json_output", "instruction_following"],
            "context_window": 128000,
            "max_tokens_limit": 16000,
        }
    ]


def build_workflow(engine: WorkflowEngine) -> Optional[Dict[str, Any]]:
    """Build a workflow definition and print a summary."""
    result = engine.build(
        TASK_CLARIFIER_OUTPUT, timeout_seconds=600, available_models=available_models()
    )
    if not result.success:
        print(f"❌ Workflow build failed: {result.error}")
        return None

    definition: Dict[str, Any] = result.output["workflow_definition"]
    print("✅ Workflow built and validated")
    print(f"Workflow ID: {definition['workflow_id']}")
    for node in definition["nodes"]:
        step = node["node_type"]  # e.g. a condition or an approval
        if step == "task":
            requirements = node["agent_component"]["model_requirements"]
            step = requirements.get("selected_model", "registry selection")
        print(f"  - {node['node_id']} (after {node['dependencies'] or 'workflow input'}): {step}")
    for warning in result.output["validation"]["warnings"]:
        print(f"⚠️  {warning}")

    # Save it to run it later
    with open("generated_workflow.json", "w") as f:
        json.dump(definition, f, indent=2)
    print("Saved to generated_workflow.json")
    return definition


def run_workflow(engine: WorkflowEngine, definition: Dict[str, Any]) -> None:
    """Execute the generated workflow; its input schema says what it expects."""
    print("Workflow input schema:")
    print(json.dumps(definition["workflow_input"]["schema"], indent=2))
    # Fill in input matching that schema, e.g.:
    # result = engine.execute(definition, {"emails": [...]})
    # print(result.output)


if __name__ == "__main__":
    if not os.environ.get("OPENAI_MODEL"):
        raise SystemExit("Set OPENAI_MODEL to the model your server serves")
    engine = create_engine()
    try:
        workflow_definition = build_workflow(engine)
    except Exception as e:
        print(f"⚠️  Build failed (is an LLM server running at OPENAI_BASE_URL?): {e}")
    else:
        if workflow_definition:
            run_workflow(engine, workflow_definition)
