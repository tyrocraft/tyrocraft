# Workflow Builder Deployment Guide

This guide explains how to build, validate, and deploy the Workflow Builder meta-workflow for the Agent Framework.

## Overview

The Workflow Builder is a meta-workflow that generates agent workflow specifications from task descriptions. It's "meta" because:

1. **Level 1:** Execute `workflow_builder.json` with a clarified task → produces agent workflow spec
2. **Level 2:** Execute generated agent workflow spec with user data → produces final output

## Build Process

### Prerequisites

- Python 3.8+
- Required dependencies: `pip install -r requirements.txt`

### Quick Start

```bash
cd agent_framework

# Build the workflow builder spec
make build

# Or run directly
python scripts/build_workflow_builder_spec.py --validate
```

### Build Script Usage

```bash
python scripts/build_workflow_builder_spec.py [OPTIONS]

Options:
  -t, --template PATH    Template file (default: templates/workflow_builder_template.json)
  -o, --output PATH      Output file (default: dist/workflow_builder.json)
  -V, --validate         Validate the generated workflow
  --dry-run              Show what would be embedded without writing
  --verbose              Print detailed information
  --list-files           List all embeddable files
```

### Example Build Commands

```bash
# Standard build with validation
python scripts/build_workflow_builder_spec.py --validate

# Build to custom location
python scripts/build_workflow_builder_spec.py --output /path/to/workflow_builder.json

# See what would be embedded
python scripts/build_workflow_builder_spec.py --dry-run --verbose

# List all embeddable files
python scripts/build_workflow_builder_spec.py --list-files
```

## Template Structure

The template file (`templates/workflow_builder_template.json`) uses `__embed__` markers for content that should be embedded at build time:

```json
{
  "component": {
    "input_schema": "__embed__:schemas/task_decomposer_input_schema.json",
    "output_schema": "__embed__:schemas/task_decomposer_output_schema.json",
    "system_prompt": "__embed__:prompts/task_decomposer/system.md"
  }
}
```

### Embed Marker Syntax

```
__embed__:<relative-path>
```

Paths are relative to the `agent_framework` directory:
- `schemas/*.json` - JSON Schema files
- `prompts/*/system.md` - System prompt files

## Makefile Targets

The project includes a Makefile for common operations:

```bash
# Build all artifacts
make build

# Build workflow builder only
make build-workflow-builder

# Dry run (show what would be built)
make build-dry-run

# List embeddable files
make list-embeddable

# Validate schemas
make validate-schemas

# Validate built workflows
make validate-workflows

# Run all tests
make test

# Run unit tests only
make test-unit

# Run integration tests only
make test-integration

# Clean build artifacts
make clean

# Show all targets
make help
```

## Output Structure

After building, the `dist/` directory contains:

```
dist/
└── workflow_builder.json    # Self-contained workflow spec
```

The generated `workflow_builder.json`:
- Contains all schemas embedded inline
- Contains all prompts embedded as strings
- Is ready for immediate execution by UniversalWorkflowExecutor
- Validates against `workflow_definition_schema.json`

## Using the Built Workflow

### Python Usage

```python
import json
from agent_framework.core import UniversalWorkflowExecutor, SchemaManager

# Load the built workflow
with open("dist/workflow_builder.json") as f:
    workflow_builder = json.load(f)

# Create executor
schema_manager = SchemaManager("./agent_framework/schemas")
executor = UniversalWorkflowExecutor(
    llm_client=your_llm_client,
    schema_manager=schema_manager
)

# Execute to generate a new workflow
result = executor.execute(
    workflow_builder,
    {
        "task_description": "Analyze customer feedback and generate insights",
        "user_context": {
            "domain": "customer support",
            "constraints": ["max 5 subtasks", "token efficient"]
        },
        "available_models": [
            {"model_id": "llama-3.1-70b", "capabilities": ["reasoning", "json_output"]}
        ]
    }
)

# The result contains the generated workflow
if result.status.value == "success":
    generated_workflow = result.output["generated_workflow"]

    # Execute the generated workflow
    final_result = executor.execute(
        generated_workflow,
        {"customer_feedback": ["feedback1", "feedback2", ...]}
    )
```

## Validation

### Schema Validation

The build script validates:
1. All required fields are present
2. No circular dependencies in subtasks
3. All embedded content is valid JSON/text
4. Custom components have required fields

### Manual Validation

```python
from agent_framework.core import UniversalWorkflowExecutor

executor = UniversalWorkflowExecutor(llm_client=mock_client, ...)
is_valid, errors = executor.validate_workflow(workflow)

if not is_valid:
    for error in errors:
        print(f"Error: {error}")
```

## Troubleshooting

### Build Errors

**"Schema not found"**
- Check that the schema file exists at the specified path
- Paths are relative to `agent_framework/`

**"Prompt not found"**
- Check that the prompt file exists
- Ensure the path includes the full relative path (e.g., `prompts/task_decomposer/system.md`)

**"Circular dependency detected"**
- Review the `depends_on` fields in subtasks
- Ensure no subtask indirectly depends on itself

### Validation Errors

**"Missing input_schema"**
- Custom components require `input_schema`, `output_schema`, and `system_prompt`
- Check that the embed marker resolved correctly

**"input_schema not embedded"**
- The embed marker was not processed
- Check the marker syntax: `__embed__:path/to/schema.json`

## Development Workflow

1. **Edit Template**: Modify `templates/workflow_builder_template.json`
2. **Edit Schemas/Prompts**: Update files in `schemas/` or `prompts/`
3. **Build**: Run `make build`
4. **Validate**: Run `make validate`
5. **Test**: Run `make test`
6. **Deploy**: Copy `dist/workflow_builder.json` to deployment location

## CI/CD Integration

Example GitHub Actions workflow:

```yaml
name: Build Workflow Builder

on: [push, pull_request]

jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v3

      - name: Set up Python
        uses: actions/setup-python@v4
        with:
          python-version: '3.10'

      - name: Install dependencies
        run: |
          cd agent_framework
          pip install -r requirements.txt

      - name: Build and validate
        run: |
          cd agent_framework
          make build
          make validate

      - name: Run tests
        run: |
          cd agent_framework
          make test

      - name: Upload artifact
        uses: actions/upload-artifact@v3
        with:
          name: workflow-builder
          path: agent_framework/dist/workflow_builder.json
```

## Best Practices

1. **Version Control**: Keep `workflow_builder_template.json` in version control, not the built output
2. **Validation**: Always validate after building
3. **Testing**: Run integration tests after schema/prompt changes
4. **Documentation**: Update this guide when adding new embed markers
5. **Token Budget**: Monitor total token usage in generated workflows
