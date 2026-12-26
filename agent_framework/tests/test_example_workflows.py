"""Every bundled example workflow must validate, and the runnable ones must execute.

The runnable examples are executed with a mock LLM that answers each call
with a minimal instance of the calling node's output schema, so the test
exercises the real engine, routing and validation without network access.
"""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List
from unittest.mock import Mock

import pytest
from openai import OpenAI

from agent_framework.basic_tools_server import build_server
from agent_framework.core import (
    EscalationStore,
    SchemaLoader,
    TinyDBEngine,
    WorkflowEngine,
    WorkflowValidator,
)
from agent_framework.core.schema_resolver import SchemaResolver

PACKAGE_DIR = Path(__file__).resolve().parent.parent
#: The examples the studio offers as templates, and those that only show a feature
EXAMPLES_DIR = PACKAGE_DIR / "workflows" / "templates"
FEATURE_EXAMPLES_DIR = PACKAGE_DIR / "examples" / "workflows"
BUILDER_DEFINITION = PACKAGE_DIR / "workflows" / "workflow_builder.json"

ALL_WORKFLOWS = [
    *sorted(EXAMPLES_DIR.glob("*.json")),
    *sorted(FEATURE_EXAMPLES_DIR.glob("*.json")),
    BUILDER_DEFINITION,
]

# Examples whose nodes only use inline/bundled schemas and whose control flow
# terminates with schema-minimal answers. The workflow builder needs real
# model output (its loops iterate over decomposed subtasks), so it is only
# validated here.
RUNNABLE = {
    # None: use the first example in the definition's workflow_input
    "simple_sequential_workflow.json": {
        "feedback_items": [{"id": "fb_001", "text": "Shipping was slow", "source": "review"}]
    },
    "parallel_analysis_workflow.json": None,
    "support_ticket_triage.json": None,
    "single_task_summary.json": None,
}


def _load(path: Path) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)  # type: ignore[no-any-return]


def minimal_instance(schema: Dict[str, Any]) -> Any:
    """Build the smallest value that satisfies the common JSON Schema keywords used here."""
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    for key in ("allOf", "anyOf", "oneOf"):
        if key in schema:
            if key == "allOf":
                merged: Dict[str, Any] = {}
                for part in schema[key]:
                    value = minimal_instance(part)
                    if isinstance(value, dict):
                        merged.update(value)
                return merged
            return minimal_instance(schema[key][0])
    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        schema_type = schema_type[0]
    if schema_type == "object" or (schema_type is None and "properties" in schema):
        properties = schema.get("properties", {})
        return {
            name: minimal_instance(properties.get(name, {})) for name in schema.get("required", [])
        }
    if schema_type == "array":
        return [minimal_instance(schema.get("items", {})) for _ in range(schema.get("minItems", 0))]
    if schema_type == "string":
        return "x" * max(schema.get("minLength", 1), 1)
    if schema_type in ("integer", "number"):
        return schema.get("minimum", 0)
    if schema_type == "boolean":
        return False
    return None


def schema_driven_llm(workflow: Dict[str, Any]) -> Mock:
    """Mock OpenAI client answering per node, keyed by the node's system prompt.

    The system prompt is embedded in the (single) instruction message.
    """
    resolver = SchemaResolver(SchemaLoader())
    answers: List[tuple] = []
    for node in workflow["nodes"]:
        if "agent_component" in node:
            config = resolver.resolve_agent_component_config(
                node["agent_component"], node["node_id"]
            )
            answers.append((config["system_prompt"], minimal_instance(config["output_schema"])))

    def create(**kwargs: Any) -> Mock:
        content = "\n".join(m["content"] for m in kwargs["messages"])
        matches = [value for prompt, value in answers if prompt in content]
        assert len(matches) == 1, f"expected one node prompt in the call, found {len(matches)}"
        answer = matches[0]
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = json.dumps(answer)
        response.usage = Mock(total_tokens=1)
        return response

    client = Mock(spec=OpenAI)
    client.chat.completions.create.side_effect = create
    return client


@pytest.mark.parametrize("path", ALL_WORKFLOWS, ids=lambda p: p.name)
def test_example_validates(path: Path) -> None:
    valid, errors = WorkflowValidator().validate(_load(path))
    assert valid, errors


@pytest.mark.parametrize("path", ALL_WORKFLOWS, ids=lambda p: p.name)
def test_example_sources_resolve(path: Path) -> None:
    resolver = SchemaResolver(SchemaLoader())
    for node in _load(path)["nodes"]:
        if "agent_component" in node:
            resolver.resolve_agent_component_config(node["agent_component"], node["node_id"])


@pytest.mark.parametrize("path", ALL_WORKFLOWS, ids=lambda p: p.name)
def test_example_needs_no_import_hooks(path: Path) -> None:
    engine = WorkflowEngine(default_model="gpt-4", llm_client=Mock(spec=OpenAI))
    assert engine.validate(_load(path)) == (True, [])


@pytest.mark.parametrize("path", sorted(EXAMPLES_DIR.glob("*.json")), ids=lambda p: p.name)
def test_a_template_is_described_and_has_an_example_input(path: Path) -> None:
    workflow = _load(path)
    assert workflow["workflow_name"] and workflow["description"]
    assert workflow["workflow_input"]["examples"]  # else test_dry_run skips it


def test_runnable_list_matches_files() -> None:
    names = {p.name for p in EXAMPLES_DIR.glob("*.json")}
    assert set(RUNNABLE) <= names


@pytest.mark.parametrize("name", sorted(RUNNABLE))
def test_example_runs_with_mock_llm(name: str) -> None:
    workflow = _load(EXAMPLES_DIR / name)
    workflow_input = RUNNABLE[name]
    if workflow_input is None:
        workflow_input = workflow["workflow_input"]["examples"][0]

    engine = WorkflowEngine(default_model="gpt-4", llm_client=schema_driven_llm(workflow))
    result = engine.execute(workflow, workflow_input)

    assert result.success, result.error
    failed = [nid for nid, r in result.node_results.items() if not r.success]
    assert failed == []


def _run_triage(classification: Dict[str, Any]) -> Any:
    workflow = _load(EXAMPLES_DIR / "support_ticket_triage.json")
    client = schema_driven_llm(workflow)
    default_create: Callable[..., Mock] = client.chat.completions.create.side_effect

    def create(**kwargs: Any) -> Mock:
        response = default_create(**kwargs)
        if "You triage customer support tickets" in str(kwargs["messages"]):
            response.choices[0].message.content = json.dumps(classification)
        return response

    client.chat.completions.create.side_effect = create
    result = WorkflowEngine(default_model="gpt-4", llm_client=client).execute(
        workflow, workflow["workflow_input"]["examples"][0]
    )
    assert result.success, result.error
    return result, client


@pytest.mark.parametrize(
    ("classification", "handler", "note"),
    [
        ({"category": "billing", "urgency": 9}, "handle_billing", "escalate"),
        ({"category": "technical", "urgency": 2}, "handle_technical", "standard_sla"),
        ({"category": "general", "urgency": 5}, "handle_general", "standard_sla"),
    ],
)
def test_triage_takes_only_the_selected_branches(
    classification: Dict[str, Any], handler: str, note: str
) -> None:
    result, client = _run_triage(classification)
    prompts = " ".join(
        str(c.kwargs["messages"]) for c in client.chat.completions.create.call_args_list
    )

    handlers = {
        "handle_billing": "billing support specialist",
        "handle_technical": "technical support engineer",
        "handle_general": "You are a customer support agent",
    }
    for node_id, marker in handlers.items():
        assert (marker in prompts) == (node_id == handler), node_id
    assert ("escalation note" in prompts) == (note == "escalate")
    assert ("standard support SLA" in prompts) == (note == "standard_sla")
    # one summary per history message
    assert prompts.count("Summarize this single customer message") == 2


@pytest.mark.parametrize(
    ("trips", "action", "amount", "asked"),
    [
        ([{"distance": 10, "unit": "mi"}, {"distance": 50, "unit": "km"}], None, 19.83, 0),
        ([{"distance": 1000, "unit": "km"}], "approve", 300, 1),
        ([{"distance": 1000, "unit": "km"}], "reject", 300, 1),
    ],
)
def test_expense_approval_runs_without_a_model(
    trips: List[Dict[str, Any]], action: Any, amount: float, asked: int
) -> None:
    workflow = _load(EXAMPLES_DIR / "expense_approval.json")
    escalations = EscalationStore(TinyDBEngine(":memory:"), poll_seconds=0.05)
    engine = WorkflowEngine(escalations=escalations, mcp_servers={"basic-tools": build_server()})
    with ThreadPoolExecutor() as pool:
        run = pool.submit(engine.execute, workflow, {"trips": trips, "rate_per_km": 0.3})
        while action and not run.done():
            for escalation in escalations.query(status="open"):
                assert escalation.context == {"amount": amount, "trips": trips}
                escalations.resolve(escalation.escalation_id, action, responder="alex")
            time.sleep(0.02)
        result = run.result(timeout=30)

    assert len(escalations.query()) == asked
    assert result.success is (action != "reject")
    assert result.output["reimbursement"]["results"][0]["value"] == amount
    assert result.output.get("approval", {}).get("action") == (
        action if action == "approve" else None
    )


def test_triage_execution_plan_lists_only_top_level_nodes() -> None:
    workflow = _load(EXAMPLES_DIR / "support_ticket_triage.json")
    engine = WorkflowEngine(default_model="gpt-4", llm_client=Mock(spec=OpenAI))
    plan = engine.get_execution_plan(workflow)

    assert plan["valid"], plan.get("errors")
    assert plan["parallel_groups"] == [
        ["classify_ticket", "summarize_history"],
        ["route_by_category", "check_urgency", "gather_context"],
        ["assemble_context"],
        ["compose_reply"],
    ]
    order = plan["execution_order"]
    assert order.index("classify_ticket") < order.index("route_by_category")
    assert plan["root_nodes"] == ["classify_ticket", "summarize_history"]
    assert plan["leaf_nodes"] == ["compose_reply"]
    assert plan["contained_nodes"] == {
        "route_by_category": ["handle_billing", "handle_technical", "handle_general"],
        "check_urgency": ["escalate", "standard_sla"],
        "gather_context": ["find_articles", "account_hints"],
        "summarize_history": ["summarize_message"],
    }
    contained = {child for children in plan["contained_nodes"].values() for child in children}
    assert not contained & set(order + plan["critical_path"])
    assert plan["total_nodes"] == len(workflow["nodes"])
