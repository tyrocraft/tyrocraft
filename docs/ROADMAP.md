# Roadmap

Planned work, each item with its GitHub issue; what is implemented is documented in the guides, not here. Close the issue and remove the item when it is done.

## Workflow Studio: Next Steps

Logins and roles: the [Workflow Studio](guide/studio.md) has no login today; a name entered in the browser is recorded with claims, answers and cancels ([#144](https://github.com/mn567250/agent-framework/issues/144)).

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
