# Workflow Engine: Remaining Work

Open gaps between the workflow definition schema, the documentation and the implementation. Implemented features are documented in the [README](../README.md) and the [Workflow Definition Schema](../agent_framework/docs/workflow_definition_schema.md); this page only lists what is left to do. Model selection and LLM parameters are covered in [LLM Parameters and Model Selection: Remaining Work](./llm_parameters_gap_analysis.md).

Last reviewed: 2026-12-13. Each item links to a GitHub issue with the details needed to implement it; close the issue and remove the item when it is done.

## Low Priority

### 12. Planned features

From [Future Implementations](../README.md#future-implementations):

- **Workflow visualization**: render the DAG (`examples/run_workflow_offline.py` prints a text trace today). [#124](https://github.com/mn567250/agent-framework/issues/124)
- **Data retrieval nodes**: native SQL/NoSQL query nodes (today: an MCP server for the database). [#125](https://github.com/mn567250/agent-framework/issues/125)
- **Python code execution nodes**: sandboxed code nodes (today: a sandboxed Python MCP server with tool approval). [#126](https://github.com/mn567250/agent-framework/issues/126)
