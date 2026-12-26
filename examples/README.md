# Examples

Runnable scripts. Unless a script says otherwise, it needs no LLM server, GPU or network: the model is a scripted stand-in (`fake_llm.py`) that replays fixed replies, so each step is visible and repeatable. To use a real model, replace `scripted_llm(...)` with an `OpenAI(base_url=..., api_key=...)` client and set the engine's `default_model` (or a node's `selected_model`) to the model your server serves.

Run them from the repository root after installing the package:

```bash
uv pip install -e .
python examples/mcp_offline_agent.py
```

| Script | Shows | Needs |
|--------|-------|-------|
| `mcp_offline_agent.py` | A task node calling MCP tools: a tool error goes back to the model, a side-effecting tool goes through the approval handler, and every call is logged | nothing |
| `mcp_stdio_agent.py` | The same workflow with its server started from `mcp.json` over stdio, with a secret passed as `${SHOP_API_TOKEN}` | nothing |
| `mcp_http_agent.py` | The same workflow against the server over HTTP, with a bearer token sent from `${SHOP_API_TOKEN}`; a wrong token fails the node | nothing |
| `rest_api_to_mcp/agent.py` | A REST API with an OpenAPI spec (`rest_api_to_mcp/api_server.py`) as MCP tools: `mcp.json` starts the reusable converter `rest_api_to_mcp/openapi_to_mcp.py` (any spec, stdio or HTTP) with the API token; a real model with `OPENAI_BASE_URL` and `OPENAI_MODEL` | the openapi extra (`pip install -e ".[openapi]"`) |
| `agent_framework_mcp_server.py` | The framework's MCP server (`agent-framework mcp`: list, build, save, validate and run workflows) on the bundled example workflows, for MCP clients such as Claude Code; `--demo` calls the tools in-process with dry runs | nothing (`OPENAI_BASE_URL` and `OPENAI_MODEL` for real runs) |
| `run_workflow_offline.py` | Runs any workflow (bundled name or JSON file) with placeholder answers and prints the plan, a trace of what ran (branches, groups, loop iterations) and what didn't; `--mermaid` adds a Mermaid diagram of the run | nothing |
| `approval_offline.py` | Human-in-the-loop: the bundled `reply_approval` workflow waits, suspended, at its human node until a "reviewer" thread answers through the shared `EscalationStore` (claim, then edit the reply) | nothing |
| `expenses_without_model.py` | A workflow without a model: the bundled `expense_approval` plus a step that books the amount with a side-effecting tool. One approval covers the decision and the booking, and `unattended_tools` books small amounts without asking | nothing |
| `triage_branches.py` | Three tickets through `support_ticket_triage`: the switch and the conditional run a different branch for each, and the others never run | nothing |
| `build_with_tools_offline.py` | `engine.build()` with an MCP server: the tool selector gives `get_order` to the lookup subtask only, which then needs a function-calling model; the built workflow is run | nothing |
| `model_selection_offline.py` | How nodes get models from the model registry: rankings, hard requirements (tools need `function_calling`, context window), and a `suggested_model` that is overruled | nothing |
| `build_workflow.py` | `engine.build()` turning a task description into a workflow | an OpenAI-compatible LLM server (`OPENAI_BASE_URL`, `OPENAI_MODEL`) |

Shared modules:

- `fake_llm.py`: stand-ins for an OpenAI-compatible client: `scripted_llm` replays fixed replies, `schema_llm` answers any node with a minimal valid output (as `agent_framework.dry_run.DryRunClient`, the studio's *Dry run*, does).
- `shop_server.py`: a small MCP server (`get_order`, `open_ticket`) used by the MCP examples, in-process or standalone over stdio or HTTP.
- `mcp.json`: the MCP server configuration of `mcp_stdio_agent.py`.

The offline scripts are run by the test suite (`agent_framework/tests/test_example_scripts.py`).
