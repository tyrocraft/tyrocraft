"""Run the offline example scripts in examples/ and check what they print."""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, List

import pytest

from agent_framework.core.records import RunNode

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"

#: Script -> lines its output must contain
EXPECTED_OUTPUT = {
    "mcp_offline_agent.py": [
        "tool   -> Error: Error executing tool get_order: no order 'A-1OO'",
        "approve? shop.open_ticket",
        "Success: True",
        "Tickets opened on the server: ['A-100: Customer asked for status']",
        "shop.get_order: failed (tool_error)",
        "shop.open_ticket: succeeded",
    ],
    "mcp_stdio_agent.py": [
        "Running the workflow with the servers in mcp.json:",
        "tool   -> Error: Error executing tool get_order: no order 'A-1OO'",
        "approve? shop.open_ticket",
        "Success: True",
    ],
    "mcp_http_agent.py": [
        '"Authorization": "Bearer ${SHOP_API_TOKEN}"',
        "Run 1, with the right token:\n  model  -> calls shop__get_order",
        "  tool   -> T-1",
        "Run 2, with a wrong token (the server answers 401):\nSuccess: False\n"
        "Error: Node 'answer_customer' failed",
        "Cannot connect to MCP server 'shop'",
    ],
    "rest_api_to_mcp/agent.py": [
        "Running the workflow with the servers in mcp.json:",
        "  tool   -> 404 Client Error: Not Found for url: http://127.0.0.1:",
        '  tool   -> {"order_id": "A-100", "status": "shipped"',
        "approve? shop.post_tickets",
        "Success: True",
        "Tickets opened through the REST API: ['A-100: Customer asked for status']",
        "  shop.post_tickets: succeeded",
    ],
    "agent_framework_mcp_server.py --demo": [
        "Tools: get_workflows, get_workflow_definition, validate_workflow, save_workflow, "
        "build_workflow, execute_workflow, get_execution_status, get_execution_events, resume_execution, "
        "cancel_execution",
        '"file": "single_task_summary.json",\n    "schema": {',
        '"workflow_file": "single_task_summary.json",\n    "status": "succeeded"',
        "error: Error executing tool execute_workflow: No model configured",
        "'execution_strategy' is a required property",
        '"workflow_file": "prebuilt:workflow_builder.json",\n    "status": "succeeded"',
    ],
    "run_workflow_offline.py": [
        "Workflow: Support Ticket Triage (dag)",
        "  route_by_category (switch): succeeded\n    handle_billing (task): succeeded\n",
        "    summarize_message (task): succeeded [iteration 1]",
        "Not run: handle_technical, handle_general, escalate",
        "Success: True",
    ],
    "run_workflow_offline.py simple_sequential_workflow --mermaid": [
        "  extract_insights (task): succeeded\n  analyze_patterns (task): succeeded\n"
        "  generate_report (task): succeeded\nNot run: none",
        "Mermaid diagram (paste into a ```mermaid block):\nflowchart TD\n",
        "    extract_insights --> analyze_patterns\n",
        "    class extract_insights,analyze_patterns,generate_report,END_generate_report succeeded\n",
        "Success: True",
    ],
    "triage_branches.py": [
        'classified as {"category": "billing", "urgency": 3}\n'
        "  route_by_category ran handle_billing\n  check_urgency ran standard_sla",
        'classified as {"category": "technical", "urgency": 9}\n'
        "  route_by_category ran handle_technical\n  check_urgency ran escalate",
        "      summarize_message (task): succeeded [iteration 1]",
        'classified as {"category": "general", "urgency": 3}\n'
        "  route_by_category ran handle_general\n  check_urgency ran standard_sla",
    ],
    "approval_offline.py": [
        "Run status while it waits: suspended",
        "Escalation: Approve the reply to the customer (node review_reply)",
        "  actions: approve, edit, reject",
        'Output: {"action": "edit", "response": {"reply": "Sorry about that!',
        "History: created (engine), claimed (alex), resolved (alex)",
        "Run status: succeeded",
    ],
    "expenses_without_model.py": [
        "Small amount:\n  asked: Approve ledger.book (tool_approval)\n  booked: [30.0], success: True",
        "Small amount, booking unattended:\n  asked: nobody\n  booked: [30.0], success: True",
        "Large amount, approved:\n  asked: Approve the reimbursement (human_task)\n"
        "  booked: [300.0], success: True",
        "  asked: Approve the reimbursement (human_task)\n  booked: [], success: False",
    ],
    "build_with_tools_offline.py": [
        "Builder steps called: Task Decomposer, Data Contract Designer, "
        "Prompt Method Recommender, Tool Selector,",
        "(valid: {'is_valid': True, 'errors': [], 'warnings': []})",
        "  look_up_order (after workflow input)\n    model: local-tool-caller\n"
        "    tools: ['shop/get_order'], max_tool_calls: 3\n    requires function_calling: True",
        "    model: local-small\n    tools: none, max_tool_calls: None\n"
        "    requires function_calling: False",
        "  model  -> calls shop__get_order",
        'look_up_order output: {"order_id": "A-100", "status": "shipped"',
    ],
    "model_selection_offline.py": [
        "  look_up_order: tool-caller (0.84); rejected: small-fast, deep-reasoner",
        "  review_policy: deep-reasoner (0.84); rejected: small-fast, tool-caller",
        "  classify: small-fast\n  look_up_order: tool-caller\n  review_policy: deep-reasoner",
        "Success: True",
    ],
}


def _run(script: str, *args: str) -> str:
    env = dict(os.environ)
    # As in an activated virtual environment: mcp.json starts servers with "python"
    env["PATH"] = os.pathsep.join([str(Path(sys.executable).parent), env.get("PATH", "")])
    for variable in ("SHOP_API_TOKEN", "OPENAI_BASE_URL", "OPENAI_MODEL"):
        env.pop(variable, None)  # the scripted model and demo token, whatever the shell has
    completed = subprocess.run(
        [sys.executable, str(EXAMPLES / script), *args],
        cwd=EXAMPLES.parent,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return completed.stdout


@pytest.mark.parametrize("command", sorted(EXPECTED_OUTPUT))
def test_example_script(command: str) -> None:
    output = _run(*command.split())
    missing: List[str] = [line for line in EXPECTED_OUTPUT[command] if line not in output]
    assert not missing, f"missing {missing} in:\n{output}"


def test_openapi_to_mcp_lists_and_serves_over_http(tmp_path: Path) -> None:
    """The converter lists a spec file's tools and serves the API's operations over HTTP."""
    pytest.importorskip("mcp_openapi_proxy")
    from agent_framework.core.mcp_tools import MCPToolManager, load_mcp_config

    sys.path.insert(0, str(EXAMPLES / "rest_api_to_mcp"))
    try:
        from api_server import build_server, openapi_spec
    finally:
        sys.path.remove(str(EXAMPLES / "rest_api_to_mcp"))
    tickets: List[str] = []
    api = build_server(0, "secret", tickets)
    threading.Thread(target=api.serve_forever, daemon=True).start()
    spec_file = tmp_path / "shop.json"
    spec_file.write_text(json.dumps(openapi_spec(f"http://127.0.0.1:{api.server_port}")))
    converter = str(EXAMPLES / "rest_api_to_mcp" / "openapi_to_mcp.py")

    listing = _run(
        "rest_api_to_mcp/openapi_to_mcp.py", str(spec_file), "--list", "--paths", "/orders"
    )
    assert (
        listing
        == "get_orders_by_order_id: Look up an order's status, carrier and delivery estimate\n"
    )

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = subprocess.Popen(
        [
            sys.executable,
            converter,
            str(spec_file),
            "--http",
            str(port),
            "--api-key-env",
            "SHOP_KEY",
        ],
        env={**os.environ, "SHOP_KEY": "secret"},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    manager = MCPToolManager(load_mcp_config({"shop": {"url": f"http://127.0.0.1:{port}/mcp"}}))
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                assert time.monotonic() < deadline, "the converter did not start"
                time.sleep(0.1)
        tools = {tool.name: tool for tool in manager.list_tools("shop")}
        assert sorted(tools) == ["get_orders_by_order_id", "post_tickets"]
        order = manager.call(tools["get_orders_by_order_id"], {"order_id": "A-100"})
        assert json.loads(order.text)["status"] == "shipped"  # the key reached the API
        ticket = manager.call(tools["post_tickets"], {"order_id": "A-100", "summary": "late"})
        assert json.loads(ticket.text) == {"ticket_id": "T-1"}
        assert tickets == ["A-100: late"]
    finally:
        manager.close()
        server.kill()
        server.communicate(timeout=10)
        api.shutdown()


def test_framework_mcp_server_keeps_stdout_for_the_protocol() -> None:
    """Over stdio, every line the server writes must be a JSON-RPC message."""
    pytest.importorskip("mcp")
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "get_workflows", "arguments": {}},
        },
    ]
    process = subprocess.Popen(
        [sys.executable, str(EXAMPLES / "agent_framework_mcp_server.py")],
        cwd=EXAMPLES.parent,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert process.stdin is not None and process.stdout is not None
    try:
        process.stdin.write("".join(json.dumps(r) + "\n" for r in requests))
        process.stdin.flush()
        messages = []
        while not any(m.get("id") == 2 for m in messages):
            line = process.stdout.readline()
            assert line, "the server closed stdout before answering"
            messages.append(json.loads(line))  # fails on anything but JSON
    finally:
        process.kill()
        process.communicate(timeout=10)

    assert all(m.get("jsonrpc") == "2.0" for m in messages)
    [answer] = [m for m in messages if m.get("id") == 2]
    content = answer["result"]["structuredContent"]
    listing = content.get("result", content)  # mcp < 2.4 wraps it in {"result": ...}
    files = [workflow["file"] for workflow in listing["workflows"]]
    assert "parallel_analysis_workflow.json" in files


def test_offline_trace_groups_interleaved_parallel_runs(capsys: pytest.CaptureFixture[str]) -> None:
    """Children print under the container that ran them, whatever the start order (#167)."""
    sys.path.insert(0, str(EXAMPLES))
    try:
        from run_workflow_offline import print_trace
    finally:
        sys.path.remove(str(EXAMPLES))

    def run(node_id: str, parent: str = "", iteration: Any = None) -> RunNode:
        return RunNode(
            node_run_id=f"{node_id}-{iteration}",
            run_id="r",
            node_id=node_id,
            node_type="task",
            status="succeeded",
            parent_node_id=parent or None,
            loop_iteration=iteration,
        )

    # Start order as parallel threads may produce it: children interleaved
    nodes = [
        run("classify"),
        run("route"),
        run("urgency"),
        run("sla", "urgency"),
        run("summaries"),
        run("summary", "summaries", 0),
        run("billing", "route"),
        run("summary", "summaries", 1),
    ]
    order = ["classify", "route", "billing", "urgency", "sla", "summaries", "summary"]

    print_trace(nodes, order=order)

    assert capsys.readouterr().out == (
        "  classify (task): succeeded\n"
        "  route (task): succeeded\n"
        "    billing (task): succeeded\n"
        "  urgency (task): succeeded\n"
        "    sla (task): succeeded\n"
        "  summaries (task): succeeded\n"
        "    summary (task): succeeded [iteration 0]\n"
        "    summary (task): succeeded [iteration 1]\n"
    )
