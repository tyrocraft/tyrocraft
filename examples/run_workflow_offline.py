#!/usr/bin/env python3
"""Run any workflow definition without a model, to see its control flow.

Each task node is answered by a stand-in (``fake_llm.schema_llm``) with the
smallest output its schema allows, so the real engine runs: validation, data
routing, branches, groups, loops and aggregation. The script prints the plan,
then a trace of the nodes that ran, which container ran them, and the ones that
did not run (e.g. branches that were not taken).

    python examples/run_workflow_offline.py                        # support_ticket_triage
    python examples/run_workflow_offline.py parallel_analysis_workflow
    python examples/run_workflow_offline.py my_workflow.json --input input.json
    python examples/run_workflow_offline.py --mermaid                # plus a Mermaid diagram

Without ``--input``, the workflow's first example input (``workflow_input.examples``)
is used. Outputs are placeholders ("x", 0, ...): use a real model for real results.
"""

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from fake_llm import schema_llm

from agent_framework.core import WorkflowEngine, WorkflowStatusLogger
from agent_framework.visualization import node_status, to_mermaid

WORKFLOWS_DIR = Path(__file__).resolve().parents[1] / "agent_framework" / "examples" / "workflows"


def load_workflow(name_or_path: str) -> Dict[str, Any]:
    path = Path(name_or_path)
    if not path.exists():
        path = WORKFLOWS_DIR / f"{name_or_path.removesuffix('.json')}.json"
    if not path.exists():
        bundled = ", ".join(p.stem for p in sorted(WORKFLOWS_DIR.glob("*.json")))
        raise SystemExit(f"No workflow file '{name_or_path}'. Bundled: {bundled}")
    with open(path, encoding="utf-8") as f:
        return json.load(f)  # type: ignore[no-any-return]


def print_trace(
    nodes: List[Dict[str, Any]], indent: str = "  ", order: Optional[List[str]] = None
) -> None:
    """The node executions as a tree, each under the container that ran it.

    Siblings follow ``order`` (the workflow's node IDs; executions of the same
    node, e.g. loop iterations, keep their start order), so the output doesn't
    depend on how parallel branches happened to interleave.
    """
    position = {node_id: i for i, node_id in enumerate(order or [])}
    ran = {node["node_id"] for node in nodes}
    children: Dict[str, List[Dict[str, Any]]] = {}
    for node in nodes:
        parent = node["parent_node_id"] if node["parent_node_id"] in ran else ""
        children.setdefault(parent, []).append(node)
    expanded: Set[str] = set()  # a container run several times lists its children once

    def visit(parent: str, level: int) -> None:
        for node in sorted(
            children.get(parent, []), key=lambda n: position.get(n["node_id"], len(position))
        ):
            iteration = node.get("loop_iteration")
            where = f" [iteration {iteration}]" if iteration is not None else ""
            print(
                f"{indent}{'  ' * level}{node['node_id']} ({node['node_type']}): "
                f"{node['status']}{where}"
            )
            if node["node_id"] not in expanded:
                expanded.add(node["node_id"])
                visit(node["node_id"], level + 1)

    visit("", 0)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("workflow", nargs="?", default="support_ticket_triage")
    parser.add_argument("--input", help="JSON file with the workflow input")
    parser.add_argument(
        "--mermaid", action="store_true", help="Also print the run as a Mermaid flowchart"
    )
    args = parser.parse_args()

    workflow = load_workflow(args.workflow)
    if args.input:
        with open(args.input, encoding="utf-8") as f:
            workflow_input = json.load(f)
    else:
        examples = workflow["workflow_input"].get("examples") or []
        if not examples:
            raise SystemExit("This workflow has no example input: pass --input")
        workflow_input = examples[0]

    status = WorkflowStatusLogger()  # in-memory: records each node execution
    engine = WorkflowEngine(
        llm_client=schema_llm(), status_logger=status, default_model="local-model"
    )

    print(f"Workflow: {workflow['workflow_name']} ({workflow['execution_strategy']})")
    print(f"Input: {json.dumps(workflow_input)}")
    plan = engine.get_execution_plan(workflow)
    if not plan["valid"]:
        raise SystemExit(f"Invalid workflow: {plan.get('errors')}")
    print("Parallel groups of the plan (top-level nodes only):")
    for index, group in enumerate(plan["parallel_groups"], 1):
        print(f"  {index}. {', '.join(group)}")
    print("Run inside their container:")
    for container, children in plan["contained_nodes"].items():
        print(f"  {container}: {', '.join(children)}")

    result = engine.execute(workflow, workflow_input)

    run = status.get_run(result.metadata["run_id"])
    assert run is not None
    print("\nWhat ran:")
    print_trace(run["nodes"], order=[node["node_id"] for node in workflow["nodes"]])
    ran = {node["node_id"] for node in run["nodes"]}
    skipped = [node["node_id"] for node in workflow["nodes"] if node["node_id"] not in ran]
    print(f"Not run: {', '.join(skipped) or 'none'}")
    if args.mermaid:
        print("\nMermaid diagram (paste into a ```mermaid block):")
        print(to_mermaid(workflow, node_status(run["nodes"])), end="")

    print(f"\nSuccess: {result.success}")
    if result.error:
        print(f"Error: {result.error}")
    print(f"Output (placeholders from the stand-in): {json.dumps(result.output)}")
    if not result.success:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
