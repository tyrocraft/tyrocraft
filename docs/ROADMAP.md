# Roadmap

Planned work and [smaller ideas](#smaller-ideas), each with its GitHub issue; what is implemented is documented in the guides, not here. Close the issue and remove the item when it is done.

## Vision Nodes

Images as input to a workflow step, for example a scanned invoice or a screenshot ([#380](https://github.com/mn567250/agent-framework/issues/380)). Model discovery already records which models accept images (`vision_understanding`).

## Data Retrieval Nodes

Data can already be retrieved through [MCP tools](guide/mcp.md#mcp-tools) (for example a database or filesystem MCP server). Native SQL and NoSQL data retrieval nodes for workflow integration ([#125](https://github.com/mn567250/agent-framework/issues/125)):

```python
# Planned node types
{
  "node_id": "fetch_customer_data",
  "node_type": "sql_query",
  "sql_config": {
    "connection": "postgresql://...",
    "query": "SELECT * FROM customers WHERE segment = :segment",
    "parameters": { "segment": { "from": "workflow_input.segment" } }
  }
}

{
  "node_id": "fetch_documents",
  "node_type": "nosql_query",
  "nosql_config": {
    "engine": "mongodb",
    "collection": "documents",
    "query": { "status": "pending" },
    "limit": 100
  }
}
```

## Python Code Execution Nodes

Code can already be run through an [MCP tool](guide/mcp.md#mcp-tools) backed by a sandboxed Python MCP server, with calls approved through `tool_approval_handler`. Secure Python execution in disposable Docker sandboxes ([#126](https://github.com/mn567250/agent-framework/issues/126)):

```python
# Planned node type
{
  "node_id": "run_analysis",
  "node_type": "python_sandbox",
  "sandbox_config": {
    "image": "python:3.11-slim",
    "timeout_seconds": 60,
    "memory_limit_mb": 512,
    "allowed_packages": ["pandas", "numpy", "scipy"],
    "network_access": false
  },
  "code": {
    "source_type": "inline",
    "inline": "import pandas as pd\nresult = pd.DataFrame(input_data).describe().to_dict()"
  },
  "input_mapping": {
    "input_data": { "from": "previous_node.output.data" }
  }
}
```

**Security features:**

- Disposable containers destroyed after execution
- Network isolation by default
- Resource limits (CPU, memory, disk)
- Allowlisted packages only
- No access to host filesystem

## Smaller ideas

- **Logins and roles for the Studio** ([#481](https://github.com/mn567250/agent-framework/issues/481)). The [Workflow Studio](guide/studio.md) has no login; a name entered in the browser is recorded with claims, answers and cancels.
- **Tool calls side by side** ([#474](https://github.com/mn567250/agent-framework/issues/474)). Those of one model message run one after another. Only for tools without side effects.
- **Compact input** ([#475](https://github.com/mn567250/agent-framework/issues/475)). Models get their input as indented JSON, 6–25% more characters than compact JSON in the bundled examples. Measure the effect on the answers first.
- **Fewer store writes** ([#476](https://github.com/mn567250/agent-framework/issues/476)). SQLite's single writer limits how many short runs the workers of a store can do. Fewer, larger transactions would help, but weaken crash recovery.
- **Analytics of long histories** ([#477](https://github.com/mn567250/agent-framework/issues/477)). The overview loads every stored run.
- **`agent-framework worker --max-jobs`** ([#478](https://github.com/mn567250/agent-framework/issues/478)). `Worker` has the limit, the command doesn't.
- **Lessons from human nodes** ([#479](https://github.com/mn567250/agent-framework/issues/479)). People teach the [agent memory](guide/running-workflows.md#agent-memory) only at failed nodes, not by what they edit or reject at human nodes.
- **Shared prompts in one step** ([#490](https://github.com/mn567250/agent-framework/issues/490)). A recommended prompt has to be saved as a file, and used in each [workflow that has the old one](guide/improvement.md), by hand.
