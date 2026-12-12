#!/usr/bin/env python3
"""How the engine picks a model for each node from the model registry.

A node without ``selected_model`` gets a model from the registry:

1. its ``suggested_model``, if that model meets the node's requirements
2. otherwise the registry's best match: models below a required capability score
   (0.6) or context window are rejected, the rest are scored on capabilities,
   reasoning depth, context window and domain tags

A node with MCP tools also requires ``function_calling``, added by the engine.

The script fills a temporary registry with three models, shows the registry's
ranking for each node's requirements, then runs a workflow and reports the model
each node was actually called with. The models are stand-ins; nothing is served.
In practice the registry is filled from model cards with
``agent_framework/scripts/populate_model_registry.py``.

    python examples/model_selection_offline.py
"""

import json
import tempfile
from pathlib import Path
from typing import Any, Dict, List

from fake_llm import answer, completion, schema_llm, tool_call, tool_results
from shop_server import build_server

from agent_framework.core import ModelRegistry, WorkflowEngine, WorkflowStatusLogger


def model(model_id: str, context: int, domains: List[str], **scores: float) -> Dict[str, Any]:
    """Registry metadata, in the shape ModelMetadataCurator produces (abridged)."""
    capability_scores = {"json_output": 0.9, "instruction_following": 0.85, **scores}
    return {
        "model_id": model_id,
        "basic_info": {"context_window": context},
        "capability_scores": capability_scores,
        "domain_tags": domains,
        "performance_characteristics": {},
        "constraints": {"max_tokens_limit": 8000},
    }


MODELS = [
    model("small-fast", 32_000, ["chat"], reasoning=0.5, function_calling=0.2),
    model("tool-caller", 128_000, ["function_calling"], reasoning=0.8, function_calling=0.9),
    model("deep-reasoner", 200_000, ["reasoning"], reasoning=0.95, function_calling=0.3),
]


def inline(schema: Any) -> Dict[str, Any]:
    return {"source_type": "inline", "inline": schema}


def task(node_id: str, requirements: Dict[str, Any], **component: Any) -> Dict[str, Any]:
    """A task node answering {"result": "..."} from the workflow's question."""
    output = {"type": "object", "required": ["result"], "properties": {"result": {}}}
    return {
        "node_id": node_id,
        "node_type": "task",
        "dependencies": [],
        "input_mapping": {"question": {"from": "workflow_input.question"}},
        "output_mapping": {"is_workflow_output": True, "consumed_by": []},
        "agent_component": {
            "input_schema": inline({"type": "object"}),
            "output_schema": inline(output),
            "system_prompt": inline(
                f"You are the {node_id} step of a customer support workflow. "
                "Answer with the requested JSON object."
            ),
            "model_requirements": requirements,
            **component,
        },
    }


# Requirements of each node. No node names a selected_model.
REQUIREMENTS = {
    "classify": {
        "required_capabilities": ["json_output"],
        "reasoning_depth": "basic",
        "domain_tags": ["chat"],
    },
    "look_up_order": {
        # function_calling is added by the engine because the node has tools;
        # the suggested model lacks it, so the registry decides
        "required_capabilities": ["json_output"],
        "reasoning_depth": "basic",
        "suggested_model": "small-fast",
    },
    "review_policy": {
        "required_capabilities": ["json_output"],
        "reasoning_depth": "expert",
        "min_context_window": 150_000,
    },
}

WORKFLOW: Dict[str, Any] = {
    "workflow_id": "model_selection_demo",
    "workflow_name": "Model selection demo",
    "version": "1.0.0",
    "execution_strategy": "sequential",
    "workflow_input": {
        "schema": inline({"type": "object", "properties": {"question": {"type": "string"}}})
    },
    "workflow_output": {"schema": inline({"type": "object"})},
    "nodes": [
        task("classify", REQUIREMENTS["classify"]),
        task(
            "look_up_order",
            REQUIREMENTS["look_up_order"],
            tools=[{"server": "shop", "tool": "get_order"}],
            max_tool_calls=2,
        ),
        task("review_policy", REQUIREMENTS["review_policy"]),
    ],
}


def stand_in_llm() -> Any:
    """Placeholder answers; the node with tools calls get_order once."""
    client = schema_llm()
    placeholder = client.chat.completions.create.side_effect

    def create(**request: Any) -> Any:
        if request.get("tools") and not tool_results(request):
            return completion(tool_call("shop__get_order", order_id="A-100"))
        if request.get("tools"):
            return completion(answer({"result": json.loads(tool_results(request)[0])}))
        return placeholder(**request)

    client.chat.completions.create.side_effect = create
    return client


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        db_path = str(Path(directory) / "models.json")
        with ModelRegistry(db_path=db_path) as registry:
            registry.add_models(MODELS)

            print("Registry ranking per node (match score, best first):")
            for node_id, requirements in REQUIREMENTS.items():
                query = dict(requirements)
                if node_id == "look_up_order":
                    query["required_capabilities"] = [
                        *query["required_capabilities"],
                        "function_calling",
                    ]
                ranking = registry.query_models(query, top_n=3, min_score=0.0)
                ranked = [
                    f"{m['model_id']} ({m['_match_score']:.2f})"
                    for m in ranking
                    if m["_match_score"]
                ]
                rejected = [m["model_id"] for m in ranking if not m["_match_score"]]
                print(
                    f"  {node_id}: {', '.join(ranked)}; rejected: {', '.join(rejected) or 'none'}"
                )

        status = WorkflowStatusLogger()
        engine = WorkflowEngine(
            llm_client=stand_in_llm(),
            model_registry_path=db_path,
            mcp_servers={"shop": build_server([])},
            status_logger=status,
        )
        result = engine.execute(WORKFLOW, {"question": "Where is my order A-100?"})

    print("\nModel each node ran with:")
    for node in status.get_node_runs(result.metadata["run_id"]):
        print(f"  {node['node_id']}: {node['model']}")
    print(f"\nSuccess: {result.success}")
    if not result.success:
        raise SystemExit(f"Workflow failed: {result.error}")


if __name__ == "__main__":
    main()
