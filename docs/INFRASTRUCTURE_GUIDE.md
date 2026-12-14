# Agent Framework Core Infrastructure

A robust Python framework for building LLM-based agents with automatic validation, error handling, and retry logic. Designed for on-premise deployment with local LLMs (qwq-32b-preview, gptoss via LM Studio) with strict token efficiency requirements.

## Architecture Overview

The framework provides six core infrastructure components:

1. **Schema Management** (Modular Architecture):
   - **SchemaLoader**: Loads JSON schemas from directory and resolves $ref references
   - **SchemaValidator**: Validates data and extracts schema constraints, required fields, and data types
   - **SchemaComparator**: Compares input/output schemas to identify shared and derived fields
   - **SchemaGuidance**: Generates human-readable schema guidance at three detail levels (simple, enhanced, full)
2. **PromptLoader**: Instance-based prompt management with thread-safe caching and variable substitution
3. **AgentComponent**: Runtime-configurable base class for building validated LLM components with dynamic schemas and prompts
4. **PrebuiltAgentComponent**: Convention-based component wrapper with automatic schema and prompt loading from files (recommended for reusable components)
5. **NoSQLEngine**: Generic database interface for persistent storage of JSON data
6. **ModelRegistry**: Intelligent model metadata storage and capability-based querying

This guide covers these building blocks. Workflows (the `WorkflowEngine`, node types, MCP tools, the workflow builder and status logging) are described in the [README](../README.md) and the [Workflow Definition Schema](../agent_framework/docs/workflow_definition_schema.md); [Architecture](./ARCHITECTURE.md) shows how the pieces fit together.

### Design Philosophy

- **Convention over Configuration**: Components follow standard naming patterns, eliminating custom boilerplate
- **Validation-First**: All inputs and outputs are validated against JSON schemas with $ref for composition
- **Automatic Correction**: Failed validations trigger retry loops with correction prompts
- **Token Efficiency**: Designed for 20k context window constraints
- **Stateless Components**: Each component is a pure transformation with metadata
- **Human-in-the-Loop**: Low confidence scores flag outputs for human review

## Project Structure

```
agent_framework/
├── core/                          # Infrastructure and workflow engine
│   ├── schema_loader.py           # Schema loading with $ref resolution
│   ├── schema_validator.py        # Schema validation and constraint extraction
│   ├── schema_comparator.py       # Schema comparison for transformations
│   ├── schema_utils.py            # Schema utility functions
│   ├── schema_guidance.py         # Human-readable schema guidance generation
│   ├── prompt_loader.py           # Prompt template management
│   ├── agent_component.py         # AgentComponent: one validated LLM call (with optional tools)
│   ├── prebuilt_agent_component.py  # PrebuiltAgentComponent: bundled schemas and prompts by name
│   ├── core_exceptions.py         # InputValidationError, OutputValidationError, LLMError
│   ├── nosql_engine.py            # NoSQLEngine, TinyDBEngine, SQLiteEngine, open_store
│   ├── assets.py                  # AssetCatalog: workflows, schemas, prompts in a store or directories
│   ├── model_registry.py          # Model metadata registry with capability matching
│   ├── workflow_engine.py         # WorkflowEngine: validate, build and execute workflows
│   ├── workflow_validator.py, dependency_graph.py, data_router.py,
│   ├── node_executor.py, result_aggregator.py, schema_resolver.py,
│   ├── workflow_exceptions.py     # Workflow execution internals
│   ├── workflow_assembly.py       # Deterministic assembly of built workflows
│   ├── mcp_tools.py               # MCP server connections and node toolboxes
│   ├── log_handler.py             # StoreLogHandler (log records in the store)
│   └── status_logger.py           # WorkflowStatusLogger (run history)
├── components/                    # Bundled components (subclasses of PrebuiltAgentComponent)
│   ├── task_clarifier.py, task_decomposer.py, data_contract_designer.py,
│   ├── method_recommender.py, tool_selector.py, model_recommender.py,
│   ├── model_metadata_curator.py, workflow_assembler.py
│   └── rice_, create_, chain_of_thought_, few_shot_, rtf_, zero_shot_, react_prompt_builder.py
├── schemas/                       # JSON schema library (using $ref for composition)
│   ├── common/                    # Reusable schema components (see common/README.md)
│   ├── {component}_input_schema.json / {component}_output_schema.json
│   ├── universal_prompt_builder_input_schema.json  # Shared by all prompt builders
│   └── workflow_definition_schema.json
├── prompts/{component}/system.md  # System prompt of each bundled component
├── workflows/                     # Prebuilt workflows (the studio lists them); workflow_builder.json is the
│                                  #   builder meta-workflow used by build()
├── examples/workflows/            # Example workflow definitions
├── scripts/
│   ├── populate_model_registry.py   # Populate the registry from model cards
│   └── rebuild_workflow_builder.py  # Regenerate workflows/workflow_builder.json
├── docs/                          # Workflow schema, LLM components and schema management docs
└── tests/                         # Test suite (pytest)
```

## Installation

### Prerequisites

Install [uv](https://docs.astral.sh/uv/), the fast Python package manager:

```bash
# macOS/Linux
curl -LsSf https://astral.sh/uv/install.sh | sh

# Windows
powershell -c "irm https://astral.sh/uv/install.ps1 | iex"
```

### Install Agent Framework

```bash
# Create virtual environment
uv venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install the package in development mode
uv pip install -e .

# For development (with testing and type checking)
uv pip install -e ".[dev]"
```

## Quick Start

### 1. Schema Management

```python
from agent_framework.core import SchemaLoader, SchemaValidator

# Initialize schema loader
schema_loader = SchemaLoader("./agent_framework/schemas")

# Load and resolve a schema
schema = schema_loader.get_resolved_schema("task_decomposer_output_schema")

# Validate data
data = {
    "decomposition_analysis": {...},
    "execution_plan": {...},
    # ...
}

is_valid, errors = SchemaValidator.validate(data, schema)
if not is_valid:
    for error in errors:
        print(f"Validation error: {error}")
```

**Key Features**:
- Automatic `$ref` resolution for schema composition
- Thread-safe caching for performance
- Detailed, human-readable error messages with JSON paths
- Support for nested and external schema references

### 2. Prompt Loading

```python
from agent_framework.core import PromptLoader

# Initialize prompt loader
prompt_loader = PromptLoader("./agent_framework/prompts")

# Load system prompt
system_prompt = prompt_loader.load_prompt("task_decomposer", "system")

# Load and render template
template = prompt_loader.load_prompt("my_component", "user_template")  # prompts/my_component/user_template.md
user_prompt = prompt_loader.render_prompt(template, {
    "task_description": "Analyze Q4 sales data",
    "user_context": "E-commerce company"
})
```

**Key Features**:
- Thread-safe caching for performance
- Automatic prompt file discovery (.md, .txt)
- Variable substitution with default values
- Validation and library management utilities

**Template Syntax**:
- Required variables: `{variable_name}`
- Optional variables with defaults: `{variable_name:default_value}`
- Preserves formatting (whitespace, newlines)

### 3. Building Components

The framework offers two approaches for building components:

#### Option A: Direct Usage with AgentComponent (Dynamic Workflows)

Perfect for agent workflows where you want to chain components dynamically:

```python
from agent_framework.core import AgentComponent
from openai import OpenAI

# Setup
llm_client = OpenAI(base_url="http://localhost:1234/v1", api_key="not-needed")

# Create and execute component in one go!
component = AgentComponent(
    llm_client=llm_client,
    llm_parameters={"model": "my-served-model", "temperature": 0.3},
    input_schema={
        "type": "object",
        "required": ["data"],
        "properties": {"data": {"type": "array"}}
    },
    output_schema={
        "type": "object",
        "required": ["analysis", "insights"],
        "properties": {
            "analysis": {"type": "string"},
            "insights": {"type": "array"}
        }
    },
    system_prompt="Analyze the data and provide key insights. Return JSON only."
)

# Execute immediately - no subclassing needed!
result = component.execute({"data": [1, 2, 3, 4, 5]})
print(result["insights"])
```

**Benefits**:
- No file dependencies (schemas/prompts defined inline)
- Perfect for dynamic workflows
- Ideal for executing agent-generated subtasks
- Full access to all AgentComponent features (validation, retry, etc.)

#### Option B: Bundled Components and PrebuiltAgentComponent

The framework's own components (task decomposer, prompt builders, model recommender, ...) are `PrebuiltAgentComponent` subclasses that load their schemas and prompt by name:

```python
from typing import Any, Dict, Optional
from openai import OpenAI
from agent_framework.core import PrebuiltAgentComponent, PromptLoader, SchemaLoader


class TaskDecomposer(PrebuiltAgentComponent):
    """Loads task_decomposer_input_schema.json, task_decomposer_output_schema.json,
    prompts/task_decomposer/system.md and, if present, prompts/task_decomposer/correction.md."""

    def __init__(
        self,
        llm_client: OpenAI,
        schema_loader: Optional[SchemaLoader] = None,
        prompt_loader: Optional[PromptLoader] = None,
        max_retries: int = 3,
        llm_parameters: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            component_name="task_decomposer",
            schema_loader=schema_loader,
            prompt_loader=prompt_loader,
            llm_client=llm_client,
            max_retries=max_retries,
            llm_parameters=llm_parameters,
        )
```

With the default loaders, `component_name` must be one of the bundled components (`task_clarifier`, `task_decomposer`, `data_contract_designer`, `method_recommender`, `tool_selector`, `model_recommender`, `model_metadata_curator`, `workflow_assembler` and the seven `*_prompt_builder`s); any other name raises `AssertionError`. When you pass both your own `SchemaLoader` and `PromptLoader`, any name is accepted, so your own file-based component loads by name too:

```python
from agent_framework.core import PrebuiltAgentComponent, PromptLoader, SchemaLoader

# Loads ./my_schemas/task_analyzer_{input,output}_schema.json,
# ./my_prompts/task_analyzer/system.md and, if present, correction.md
analyzer = PrebuiltAgentComponent(
    component_name="task_analyzer",
    llm_client=llm_client,
    schema_loader=SchemaLoader("./my_schemas"),
    prompt_loader=PromptLoader("./my_prompts"),
    llm_parameters={"model": "my-served-model"},
)
```

**Choosing the model.** The model comes from `llm_parameters["model"]`; there is no default, so without it the call raises `LLMError` before any request is sent. Every bundled component class takes it too: `TaskDecomposer(llm_client, llm_parameters={"model": "..."})`, the same as `PrebuiltAgentComponent("task_decomposer", llm_client, llm_parameters={"model": "..."})`. In workflows the engine sets the model per node: `selected_model` (explicit or from a model recommender), else registry selection, else `WorkflowEngine(default_model=...)`; with none of these the node fails with an error naming it.

### 4. Using Components

```python
from openai import OpenAI
from agent_framework.core import InputValidationError, OutputValidationError, PrebuiltAgentComponent

# Configure LLM client (LM Studio with OpenAI-compatible API)
llm_client = OpenAI(
    base_url="http://localhost:1234/v1",
    api_key="not-needed"  # LM Studio doesn't require API key
)

# Create component (automatically loads schemas and prompts)
decomposer = PrebuiltAgentComponent(
    "task_decomposer", llm_client, llm_parameters={"model": "local-model"}
)

# Execute with automatic validation
input_data = {
    "task_description": "Analyze Q4 sales and create executive report",
    "user_context": "E-commerce company, 50k products"
}

try:
    result = decomposer.execute(input_data)
    metadata = decomposer.get_execution_metadata()  # an ExecutionMetadata dataclass

    print(f"Success! Confidence: {metadata.confidence}")
    print(f"Attempts: {metadata.attempts}")

    if metadata.requires_human_review:
        print("⚠️  Low confidence - human review recommended")

    # Use result
    if result["decomposition_analysis"]["requires_decomposition"]:
        subtasks = result["execution_plan"]["subtasks"]
        print(f"Decomposed into {len(subtasks)} subtasks")

except InputValidationError as e:
    print(f"Invalid input: {e}")

except OutputValidationError as e:
    print(f"Failed to generate valid output after {e.attempts} attempts")
    print(f"Errors: {e.errors}")
```

## Core Components

### Schema Management (Refactored Architecture)

The schema management system has been refactored with clear separation of concerns into three specialized classes:

#### SchemaLoader

**Purpose**: Loads JSON schemas from disk and resolves $ref references.

**Key Features**:
- Thread-safe caching of loaded and resolved schemas
- Automatic $ref resolution for schema composition
- Support for nested and external schema references

A relative directory is resolved against the current working directory; without an argument the bundled schemas are used.

**Methods**:
- `load_schema(name)`: Load raw schema from file
- `get_resolved_schema(name)`: Get fully resolved schema (all `$ref` expanded)
- `preload_schemas(names)`: Preload multiple schemas
- `clear_cache()`: Clear schema cache

**Example**:
```python
from agent_framework.core import SchemaLoader

loader = SchemaLoader("./schemas")
raw_schema = loader.load_schema("task_decomposer_output_schema")
resolved_schema = loader.get_resolved_schema("task_decomposer_output_schema")
```

#### SchemaValidator

**Purpose**: Validates data against schemas and extracts schema information.

**Key Features**:
- Static validation methods (no instance required)
- Constraint extraction (enums, min/max, patterns, formats)
- Required field identification
- Data type extraction
- Human-readable error messages

**Methods**:
- `validate(data, schema)`: **[STATIC]** Validate data against schema
- `extract_constraints(schema)`: **[STATIC]** Extract validation constraints
- `extract_required_fields(schema)`: **[STATIC]** Extract required fields
- `extract_data_types(schema)`: **[STATIC]** Extract field data types
- `get_field_schema(schema, field_path)`: **[STATIC]** Get schema for specific field
- `is_field_optional(schema, field_path)`: **[STATIC]** Check if field is optional

**Example**:
```python
from agent_framework.core import SchemaValidator

# Validate data
is_valid, errors = SchemaValidator.validate(data, schema)

# Extract constraints
constraints = SchemaValidator.extract_constraints(schema)
print(constraints)
# {
#     'age': {'minimum': 0, 'maximum': 120},
#     'email': {'format': 'email'},
#     'status': {'enum': ['active', 'inactive']}
# }

# Extract required fields
required = SchemaValidator.extract_required_fields(schema)
print(required)  # {'name', 'age', 'address.street'}

# Extract data types
types = SchemaValidator.extract_data_types(schema)
print(types)  # {'name': 'string', 'age': 'number', ...}
```

#### SchemaComparator

**Purpose**: Compares input and output schemas to identify shared and derived fields.

**Key Features**:
- Identify fields that can be passed through without transformation
- Find fields that must be derived or computed
- Detect type changes between input and output
- Support workflow planning and data transformation analysis

**Methods**:
- `find_identical_fields(input_schema, output_schema)`: **[STATIC]** Find shared fields
- `find_derived_fields(input_schema, output_schema)`: **[STATIC]** Find fields to derive
- `find_field_type_changes(input_schema, output_schema)`: **[STATIC]** Find type changes
- `get_transformation_summary(input_schema, output_schema)`: **[STATIC]** Get comprehensive summary
- `compare_required_fields(input_schema, output_schema)`: **[STATIC]** Compare required fields

**Example**:
```python
from agent_framework.core import SchemaComparator

# Find fields in both schemas
identical = SchemaComparator.find_identical_fields(input_schema, output_schema)
print(identical)  # {'task_id', 'user_context', 'timestamp'}

# Find fields that need to be derived
derived = SchemaComparator.find_derived_fields(input_schema, output_schema)
print(derived)
# {
#     'analysis': {'type': 'string'},
#     'confidence': {'type': 'number', 'minimum': 0, 'maximum': 1}
# }

# Get transformation summary
summary = SchemaComparator.get_transformation_summary(input_schema, output_schema)
print(f"Passthrough: {summary['passthrough_fields']}")
print(f"Derived: {list(summary['derived_fields'].keys())}")
print(f"Type changes: {summary['type_changes']}")
```

**Benefits of Refactored Architecture**:

1. **Separation of Concerns**: Each class has a single, well-defined responsibility
2. **Testability**: Individual components can be tested in isolation (93-95% code coverage)
3. **Flexibility**: Use specialized classes directly based on your needs
4. **Maintainability**: Changes to one aspect (loading, validation, comparison) don't affect others
5. **Type Safety**: Clear interfaces and static methods for better IDE support

**Error Handling**:
- `FileNotFoundError`: Schema file doesn't exist
- `json.JSONDecodeError`: Invalid JSON in schema file
- `SchemaReferenceError`: Cannot resolve a `$ref` pointer (missing file or JSON pointer)
- `SchemaError`: Schema itself is invalid

#### SchemaGuidance

**Purpose**: Generates human-readable schema guidance at different detail levels for LLM consumption.

The SchemaGuidance class transforms JSON schemas into formatted guidance strings that can be included in LLM prompts. It provides three levels of detail to match different use cases, from simple constraint lists to comprehensive field documentation.

**Key Features**:
- Three granularity levels: Simple, Enhanced, Full
- Automatic constraint extraction and formatting
- Support for all JSON Schema validation rules
- Sorted, consistent output
- Built on schema utility functions

**Usage Example**:

```python
from agent_framework.core.schema_guidance import SchemaGuidance

# Create guidance generator with your schema
schema = {
    "type": "object",
    "required": ["priority", "subtask_id"],
    "properties": {
        "priority": {
            "type": "string",
            "enum": ["low", "medium", "high", "critical"],
            "description": "Priority level for execution"
        },
        "estimated_complexity": {
            "type": "integer",
            "minimum": 1,
            "maximum": 10,
            "description": "Estimated complexity level"
        },
        "execution_description": {
            "type": "string",
            "minLength": 2,
            "maxLength": 1000,
            "description": "Detailed description of the execution"
        },
        "subtask_id": {
            "type": "string",
            "pattern": "^ST[0-9]{3}$",
            "description": "Unique identifier"
        }
    }
}

guidance = SchemaGuidance(schema)
```

**Three Levels of Guidance**:

**1. Simple Guide** - Basic constraints only:
```python
simple = guidance.generate_simple_guide()
print(simple)
# Output:
# - estimated_complexity: must be between 1 and 10
# - execution_description: must have a length between 2 and 1000 characters
# - priority: must be one of ['low', 'medium', 'high', 'critical']
# - subtask_id: must match pattern ^ST[0-9]{3}$
```

Use when: You need a concise constraint reference for prompts with tight token budgets.

**2. Enhanced Guide** - Adds types and mandatory/optional flags:
```python
enhanced = guidance.generate_enhanced_guide()
print(enhanced)
# Output:
# Mandatory elements:
# - priority (type: string): must be one of ['low', 'medium', 'high', 'critical']
# - subtask_id (type: string): must match pattern ^ST[0-9]{3}$
# Optional elements:
# - estimated_complexity (type: integer): must be between 1 and 10
# - execution_description (type: string): must have a length between 2 and 1000 characters
```

Use when: You need to distinguish required vs optional fields and show data types.

**3. Full Guide** - Complete with paths, types, constraints, and descriptions:
```python
full = guidance.generate_full_guide()
print(full)
# Output:
# Mandatory elements:
# - priority (type: string): must be one of ['low', 'medium', 'high', 'critical'] // Priority level for execution
# - subtask_id (type: string): must match pattern ^ST[0-9]{3}$ // Unique identifier
# Optional elements:
# - estimated_complexity (type: integer): must be between 1 and 10 // Estimated complexity level
# - execution_description (type: string): must have a length between 2 and 1000 characters // Detailed description of the execution
```

Use when: You need comprehensive field documentation for complex schemas or correction prompts.

**Supported Constraints**:

The SchemaGuidance class formats all standard JSON Schema validation rules:

| Constraint Type | Schema Keywords | Output Format |
|----------------|-----------------|---------------|
| **Enumerations** | `enum` | `must be one of ['val1', 'val2']` |
| **Numeric ranges** | `minimum`, `maximum` | `must be between X and Y` |
| **Exclusive bounds** | `exclusiveMinimum`, `exclusiveMaximum` | `must be between X and Y` |
| **String length** | `minLength`, `maxLength` | `must have a length between X and Y characters` |
| **Array items** | `minItems`, `maxItems` | `must have between X and Y items` |
| **Patterns** | `pattern` | `must match pattern <regex>` |
| **Formats** | `format` | `must be valid <format> format` |
| **Uniqueness** | `uniqueItems` | `must have unique items` |

**Integration with LLM Components**:

Use SchemaGuidance in system prompts to provide clear validation rules:

```python
from agent_framework.core import AgentComponent, SchemaGuidance

# Define your output schema
output_schema = {
    "type": "object",
    "required": ["result", "confidence"],
    "properties": {
        "result": {
            "type": "string",
            "minLength": 10,
            "description": "The analysis result"
        },
        "confidence": {
            "type": "number",
            "minimum": 0,
            "maximum": 1,
            "description": "Confidence score"
        }
    }
}

# Generate guidance
guidance = SchemaGuidance(output_schema)
schema_guide = guidance.generate_enhanced_guide()

# Include in system prompt
system_prompt = f"""
You are a data analyzer. Analyze the input and return results.

## Output Requirements

{schema_guide}

Return ONLY valid JSON matching these requirements.
"""

component = AgentComponent(
    llm_client=llm_client,
    input_schema=input_schema,
    output_schema=output_schema,
    system_prompt=system_prompt
)
```

**Nested Schema Support**:

For nested schemas, the full guide includes complete JSON paths:

```python
nested_schema = {
    "type": "object",
    "required": ["subtask"],
    "properties": {
        "subtask": {
            "type": "object",
            "required": ["priority", "metadata"],
            "properties": {
                "priority": {"type": "string", "enum": ["low", "high"]},
                "metadata": {
                    "type": "object",
                    "required": ["subtask_id"],
                    "properties": {
                        "subtask_id": {"type": "string", "pattern": "^ST[0-9]{3}$"}
                    }
                }
            }
        }
    }
}

guidance = SchemaGuidance(nested_schema)
full = guidance.generate_full_guide()
# Output includes paths like:
# - subtask.priority (type: string): must be one of ['low', 'high']
# - subtask.metadata.subtask_id (type: string): must match pattern ^ST[0-9]{3}$
```

**Use Cases**:

1. **System Prompts**: Include schema guidance to help LLMs understand output requirements
2. **Correction Prompts**: Show validation errors with schema guidance for better fixes
3. **API Documentation**: Generate human-readable API contract documentation
4. **Validation Messages**: Create user-friendly error messages from schema constraints
5. **Prompt Engineering**: Provide clear, concise schema information in token-constrained prompts

**Benefits**:

- **Token Efficient**: Generates concise guidance instead of full JSON schemas
- **Human-Readable**: Formats constraints in natural language
- **Consistent**: Always produces sorted, deterministic output
- **Flexible**: Three detail levels for different use cases
- **Comprehensive**: Supports all JSON Schema validation keywords

### PromptLoader

**Purpose**: Loads prompt templates from directory and provides rendering utilities.

The PromptLoader class provides instance-based prompt management with thread-safe caching and automatic file discovery, following the same design principles as SchemaLoader.

**Key Features**:
- Thread-safe caching of loaded prompts
- Automatic file extension discovery (.md, .txt)
- Variable substitution with default values
- Prompt library validation
- Preloading for performance optimization

**Methods**:
- `load_prompt(component, type)`: Load prompt file from disk
- `render_prompt(template, variables)`: Render with variable substitution
- `get_available_prompts()`: Get all available prompts by component
- `validate_prompt_library()`: Validate prompt structure and encoding
- `preload_prompts(prompts)`: Preload multiple prompts for performance
- `clear_cache()`: Clear prompt cache

**Directory Convention**:
```
prompts/
├── component_name/
│   ├── system.md          # System prompt (required by components)
│   ├── correction.md      # Optional: extra guidance used from the 3rd correction on
│   └── user_template.md   # Any other prompt type you load yourself
```

**Example**:
```python
from agent_framework.core import PromptLoader

# Initialize loader
loader = PromptLoader("./prompts")

# Load prompts
system_prompt = loader.load_prompt("task_decomposer", "system")
template = loader.load_prompt("my_component", "user_template")

# Render template with variables
rendered = loader.render_prompt(template, {
    "task_description": "Analyze data",
    "context": "E-commerce"
})

# Preload prompts for performance
loader.preload_prompts([
    ("task_decomposer", "system"),
    ("task_clarifier", "system")
])

# Validate prompt library
is_valid, errors = loader.validate_prompt_library()
if not is_valid:
    for error in errors:
        print(f"  - {error}")
```

### AgentComponent

**Runtime-configurable component** providing the validation pipeline and retry logic with schemas and prompt passed in directly.

**Key Feature**: AgentComponent needs no files, which makes it suitable for executing agent workflows by chaining instances with different data contracts and prompts. The `WorkflowEngine` creates one per task node.

**Instantiation**:

```python
from agent_framework.core import AgentComponent

# Define schemas and prompt directly
component = AgentComponent(
    input_schema={"type": "object", "required": ["data"], "properties": {"data": {"type": "string"}}},
    output_schema={"type": "object", "required": ["result"], "properties": {"result": {"type": "string"}}},
    system_prompt="Process the input data and return structured results.",
    llm_client=llm_client,
    llm_parameters={"model": "my-served-model", "temperature": 0.2},  # sent with every request
    max_retries=4,                     # total attempts (default 4)
    custom_correction_prompt=None,     # extra guidance for the 4th and later attempts
)

# Execute immediately - no file dependencies!
result = component.execute({"data": "..."})
```

**Core Features**:
- Runtime schema and prompt configuration
- Multi-step validation of inputs and outputs
- Progressive retry strategy with escalating schema guidance
- Derived field validation using SchemaComparator
- Strict response structure enforcement (`response_format` with the output schema)
- Optional tool calls: with a toolbox (set by the engine for nodes with MCP tools), the model may call tools before it answers
- Execution metadata tracking

**Execution Pipeline**:
1. Validate input (fail fast with `InputValidationError`)
2. Build the instruction: system prompt, input data and schema guidance
3. Call the LLM (`chat.completions.create`)
4. Parse the response as JSON
5. Validate the output against the schema, required fields and derived fields
6. **If validation fails**: try again with more guidance, up to `max_retries` attempts in total
7. Return the validated output; raise `OutputValidationError` if no attempt was valid

**Retry Strategy**:
- **Attempt 1**: simple schema guidance (constraints only)
- **Attempt 2**: enhanced guidance (types, required/optional)
- **Attempt 3**: full guidance (paths and descriptions)
- **Attempt 4+**: correction prompt with the previous answer and its validation errors (plus `custom_correction_prompt`, if set)
- **Confidence**: `1.0 - (attempts - 1) × 0.2`
- **Human review flag**: set when confidence < 0.7

**Execution Metadata** (`component.get_execution_metadata()` returns an `ExecutionMetadata` dataclass; read its attributes, e.g. `metadata.confidence`):
```python
ExecutionMetadata(
    attempts=2,
    confidence=0.8,
    validation_errors=[...],
    input_valid=True,
    output_valid=True,
    requires_human_review=False,
    total_tokens=2847,
    execution_time_ms=1523,
    tool_calls=0,
)
```

### Extending AgentComponent

For custom pre- or post-processing, subclass `AgentComponent` and wrap `execute()`:

```python
from agent_framework.core import AgentComponent

class MyCustomComponent(AgentComponent):
    def execute(self, input_data):
        processed_input = self.preprocess(input_data)
        result = super().execute(processed_input)  # validation and retries
        return self.postprocess(result)

    def preprocess(self, data):
        return data

    def postprocess(self, data):
        return data
```

**Benefits**:
- **Progressive guidance**: Automatic escalation of schema detail
- **Token efficiency**: Simple guidance first, detailed only when needed
- **Consistent pipeline**: All components use the same retry strategy

### PrebuiltAgentComponent: Convention-Based Loading

`PrebuiltAgentComponent(component_name, llm_client, schema_loader=None, prompt_loader=None, llm_parameters=None, max_retries=3)` loads, for a bundled component name:

```
agent_framework/
├── schemas/
│   ├── {component_name}_input_schema.json
│   └── {component_name}_output_schema.json
└── prompts/
    └── {component_name}/
        ├── system.md
        └── correction.md   # optional, used as custom_correction_prompt
```

Pass your own `SchemaLoader`/`PromptLoader` to load a component's files from other directories. With both loaders given, any component name is accepted; with a default loader, only the bundled names (see [Option B](#option-b-bundled-components-and-prebuiltagentcomponent)).

### NoSQLEngine

Generic database interface for persistent storage of JSON data with support for collections, queries, and CRUD operations.

**Design Goals**:
- **Database Agnostic**: Abstract interface allows swapping backends (TinyDB, SQLite, MongoDB, etc.); `open_store(location)` picks TinyDB or SQLite from the location (see *Choosing a store* in the README)
- **Type Safe**: Full type hints for all operations
- **Thread Safe**: Safe for concurrent operations
- **Simple API**: Intuitive methods matching common NoSQL patterns
- **JSON Native**: Designed for JSON document storage and retrieval

**Methods**:
- `insert(collection, document)`: Insert a single document, returns document ID
- `insert_many(collection, documents)`: Insert multiple documents, returns list of IDs
- `find(collection, query, limit, skip)`: Find documents matching a query
- `find_one(collection, query)`: Find first matching document
- `update(collection, query, update_data)`: Update all matching documents
- `update_one(collection, query, update_data)`: Update first matching document
- `delete(collection, query)`: Delete all matching documents
- `delete_one(collection, query)`: Delete first matching document
- `count(collection, query)`: Count matching documents
- `drop_collection(collection)`: Remove an entire collection
- `list_collections()`: List all collection names
- `close()`: Close database connection
- `transaction()`: Re-entrant context manager for check-then-write sequences (atomic within the process by default; across processes for SQLite)
- `refresh()`: Drop cached data so the next read sees other processes' writes (TinyDB clears its query caches; SQLite needs nothing)

**Query Operators** (TinyDB and SQLite implementations):
- `$eq`: Equal (default if no operator specified)
- `$gt`: Greater than
- `$gte`: Greater than or equal
- `$lt`: Less than
- `$lte`: Less than or equal
- `$ne`: Not equal
- `$in`: Value in array
- `$contains`: Array contains value
- `$exists`: Field exists (true/false)

**Available Implementations**:

#### TinyDBEngine

Lightweight, file-based JSON database suitable for development and small-scale deployments.

**Features**:
- No server required (embedded database)
- File-based or in-memory storage
- Thread-safe operations with RLock
- Automatic ID generation
- Context manager support
- Automatic timestamps (_created_at, _updated_at)

**Usage Example**:

```python
from agent_framework.core.nosql_engine import TinyDBEngine

# Create file-based engine
engine = TinyDBEngine(db_path="./data/agent.db")

# Or use in-memory for testing
engine = TinyDBEngine(db_path=":memory:")

# Insert documents
model_id = engine.insert("model_registry", {
    "model_name": "gpt-4",
    "capabilities": ["reasoning", "code_generation"],
    "max_tokens": 8192
})

# Query with filters
reasoning_models = engine.find("model_registry", {
    "capabilities": {"$contains": "reasoning"}
})

# Complex queries with multiple conditions
fast_models = engine.find("model_registry", {
    "max_tokens": {"$gte": 8000},
    "capabilities": {"$contains": "reasoning"}
})

# Update documents
engine.update_one(
    "model_registry",
    {"model_name": "gpt-4"},
    {"max_tokens": 128000}
)

# Pagination
page_1 = engine.find("workflows", limit=10, skip=0)
page_2 = engine.find("workflows", limit=10, skip=10)

# Count documents
total_models = engine.count("model_registry")
reasoning_count = engine.count("model_registry", {
    "capabilities": {"$contains": "reasoning"}
})

# Use as context manager
with TinyDBEngine(db_path="./data/agent.db") as engine:
    engine.insert("workflows", {"name": "test"})
    workflows = engine.find("workflows")
# Automatically closed

# Close connection
engine.close()
```

**Use Cases**:

1. **Model Registry** - Store and retrieve model metadata:
```python
# Register models
engine.insert("model_registry", {
    "model_name": "gpt-4",
    "provider": "openai",
    "capabilities": ["reasoning", "code"],
    "cost_per_1k_tokens": 0.03
})

# Find cost-effective models
cheap_models = engine.find("model_registry", {
    "cost_per_1k_tokens": {"$lt": 0.02}
})
```

2. **Workflow Execution Tracking** - Track agent workflow state:
```python
# Create workflow
workflow_id = engine.insert("workflows", {
    "name": "data-processing",
    "status": "pending",
    "steps": ["extract", "transform", "load"],
    "current_step": 0
})

# Update progress
engine.update_one(
    "workflows",
    {"name": "data-processing"},
    {"status": "running", "current_step": 1}
)

# Query active workflows
active = engine.find("workflows", {"status": "running"})
```

3. **Component Output Caching** - Cache LLM component results:
```python
# Store component output
engine.insert("component_cache", {
    "component": "task_decomposer",
    "input_hash": "abc123",
    "output": {...},
    "confidence": 0.9,
    "timestamp": "2024-01-15T10:30:00Z"
})

# Check cache before executing
cached = engine.find_one("component_cache", {
    "component": "task_decomposer",
    "input_hash": "abc123"
})
```

#### SQLiteEngine

SQLite from Python's standard library, for large histories and stores shared by several processes.

**Features**:
- No server and no extra dependency; file-based or in-memory (`sqlite:///:memory:`)
- WAL mode: readers never wait; `transaction()` is `BEGIN IMMEDIATE`, atomic across processes
- A field queried by equality or `$in` gets an expression index with the next write
- Same query and update semantics as TinyDBEngine, except that comparing values of different types matches nothing instead of raising, and `$contains` matches array elements only
- Keep the file on a local disk: WAL doesn't work on network file systems

```python
from agent_framework.core import SQLiteEngine, open_store

engine = SQLiteEngine(db_path="./data/agent.sqlite")
engine = open_store("./data/agent.sqlite")  # the same, chosen by location

with engine.transaction():  # check-then-write, atomic across processes
    if not engine.find_one("locks", {"name": "job"}):
        engine.insert("locks", {"name": "job"})
```

**Extending with MongoDB**:

The abstract `NoSQLEngine` interface makes it simple to add MongoDB support:

```python
from agent_framework.core.nosql_engine import NoSQLEngine
from pymongo import MongoClient

class MongoDBEngine(NoSQLEngine):
    def __init__(self, connection_string: str, database: str):
        self.client = MongoClient(connection_string)
        self.db = self.client[database]

    def insert(self, collection: str, document: dict) -> str:
        result = self.db[collection].insert_one(document)
        return str(result.inserted_id)

    # Implement other methods...
```

Then use it identically:

```python
# Swap from TinyDB to MongoDB - no code changes!
# engine = TinyDBEngine(db_path="./data/agent.db")
engine = MongoDBEngine(
    connection_string="mongodb://localhost:27017",
    database="agent_framework"
)

# Same API works with both backends
engine.insert("model_registry", {...})
models = engine.find("model_registry", {...})
```

**Thread Safety**:

TinyDBEngine uses `threading.RLock` for thread-safe operations:

```python
from concurrent.futures import ThreadPoolExecutor

def insert_model(engine, model_name):
    engine.insert("models", {"name": model_name})

# Safe to use from multiple threads
with ThreadPoolExecutor(max_workers=5) as executor:
    for i in range(10):
        executor.submit(insert_model, engine, f"model_{i}")
```

**Best Practices**:

1. **Use context managers** for automatic cleanup:
   ```python
   with TinyDBEngine(db_path="./data.db") as engine:
       # Work with engine
       pass  # Automatically closed
   ```

2. **Use SQLite for large or shared stores**: `SQLiteEngine` indexes the fields you look up by equality automatically; TinyDB has no indexes and rewrites its file on every write:
   ```python
   from agent_framework.core import open_store

   engine = open_store("./data/agent.sqlite")
   ```

3. **Validate data** before inserting:
   ```python
   from agent_framework.core import SchemaLoader, SchemaValidator

   schema_loader = SchemaLoader("./schemas")
   schema = schema_loader.get_resolved_schema("model_schema")
   is_valid, errors = SchemaValidator.validate(data, schema)
   if is_valid:
       engine.insert("models", data)
   ```

4. **Use automatic timestamps**:
   ```python
   # TinyDB engine adds these automatically
   doc = engine.find_one("models", {"name": "gpt-4"})
   print(doc["_created_at"])  # ISO 8601 timestamp
   print(doc["_updated_at"])  # Updated on each update
   ```

### ModelRegistry

High-level registry for storing and querying model metadata with intelligent capability-based matching. Built on top of the NoSQLEngine to provide domain-specific operations for model management.

**Design Goals**:
- **Intelligent Matching**: Score and rank models based on requirement fit
- **Capability-Based**: Query by required/optional capabilities with threshold filtering
- **Context-Aware**: Filter by reasoning depth, context window, domain tags
- **Metadata-Rich**: Store comprehensive model information from ModelMetadataCurator
- **Query-Optimized**: Return top N models in format expected by ModelRecommender

**Key Features**:
- Capability scoring with configurable thresholds
- Multi-factor ranking algorithm
- Automatic format transformation for ModelRecommender
- Hard requirement enforcement (context window, required capabilities)
- Soft preference optimization (optional capabilities, domain tags)

**Usage Example**:

```python
from agent_framework.core import ModelRegistry

# Initialize registry
registry = ModelRegistry(db_path="./data/model_registry.db")

# Add model (from ModelMetadataCurator output)
registry.add_model(curated_model_metadata)

# Query models based on requirements
requirements = {
    "required_capabilities": ["reasoning", "json_output"],
    "optional_capabilities": ["code_generation"],
    "reasoning_depth": "advanced",
    "min_context_window": 32000,
    "domain_tags": ["code", "reasoning"]
}

# Get top 5 matching models
top_models = registry.query_models(requirements, top_n=5)

# Returns models in ModelRecommender input format
for model in top_models:
    print(f"{model['model_id']}: {model['_match_score']:.2f}")
    print(f"  Capabilities: {model['capabilities']}")
    print(f"  Context: {model['context_window']} tokens")
```

**Methods**:
- `add_model(metadata)`: Add single model to registry
- `add_models(models)`: Add multiple models at once
- `get_model(model_id)`: Retrieve model by ID
- `update_model(model_id, data)`: Update model metadata
- `delete_model(model_id)`: Remove model from registry
- `list_all_models()`: Get all models
- `count_models()`: Count total models
- `query_models(requirements, top_n, min_score)`: Intelligent model search
- `clear_registry()`: Remove all models

**Query Scoring Algorithm**:

The registry uses a multi-factor scoring system (0-1 scale):

1. **Required Capabilities (40%)**: All required capabilities must meet threshold (0.6)
   - Models failing this are rejected (score = 0)
   - Scoring: Average of capability scores

2. **Optional Capabilities (15%)**: Bonus for meeting optional capabilities
   - Threshold: 0.5
   - Scoring: Average of met optional capability scores

3. **Reasoning Depth (20%)**: Match reasoning level requirement
   - Basic: 0.4, Intermediate: 0.6, Advanced: 0.75, Expert: 0.9
   - Models below requirement are penalized

4. **Context Window (15%)**: Hard requirement, bonus for larger contexts
   - Models below minimum are rejected (score = 0)
   - Bonus for context > minimum (up to 2x)

5. **Domain Tags (10%)**: Match domain expertise
   - Scoring: Proportion of matching tags

**Capability Thresholds**:
```python
CAPABILITY_THRESHOLD_REQUIRED = 0.6  # Required capabilities
CAPABILITY_THRESHOLD_OPTIONAL = 0.5  # Optional capabilities
```

**Query Requirements Format**:
```python
requirements = {
    # Required fields
    "required_capabilities": ["reasoning", "json_output"],  # Must meet threshold

    # Optional fields
    "optional_capabilities": ["code_generation"],           # Bonus if met
    "reasoning_depth": "advanced",                          # basic|intermediate|advanced|expert
    "min_context_window": 32000,                            # Minimum context size
    "structured_output": "json_schema",                     # json_schema|json_mode|none
    "domain_tags": ["code", "reasoning"]                    # Domain expertise
}
```

**Output Format**:

Models are returned in `ModelRecommender` input format (available_models):
```python
{
    "model_id": "qwen/qwen-2.5-72b",
    "model_name": "qwen/qwen-2.5-72b",
    "provider": "qwen",                              # Extracted from model_id
    "capabilities": ["reasoning", "code_generation"], # Filtered by threshold
    "context_window": 32768,
    "max_tokens_limit": 4096,
    "structured_output_support": {
        "json_schema": True,                         # json_output >= 0.8
        "json_mode": True                            # json_output >= 0.6
    },
    "temperature_range": {
        "recommended_min": 0.0,                      # From default_parameters
        "recommended_max": 1.0,
        "default": 0.7
    },
    "performance_characteristics": {
        "inference_speed": "fast",
        "reasoning_quality": "excellent",
        "schema_adherence": "excellent"
    },
    "deployment_config": {                           # If available
        "endpoint_url": "http://...",
        "api_type": "openai",
        "health_check": True
    },
    "metadata": {
        "release_date": "2024-01-15T10:00:00Z",
        "parameter_count": "72B",
        "specializations": ["code", "reasoning"]     # domain_tags
    },
    "_match_score": 0.87                             # Internal ranking score
}
```

**Population Script**:

Use the provided script to populate the registry from model cards and deployment configs:

```bash
python agent_framework/scripts/populate_model_registry.py \
    --model-cards-dir ./examples/model_registry/model_cards \
    --deployment-configs-dir ./examples/model_registry/deployment_configs \
    --registry-db ./data/model_registry.db \
    --llm-client openai \
    --base-url http://localhost:8000/v1 \
    --model my-served-model \
    --api-key YOUR_API_KEY
```

`--model` names the model that curates the metadata (default: the `OPENAI_MODEL` environment variable; with neither, the script exits with an error, as there is no implicit default model). `--base-url` points the client at a local OpenAI-compatible server (default: `OPENAI_BASE_URL`; omit both to use api.openai.com). `--dry-run` curates without writing to the registry; `--verbose` enables debug logging.

**Directory Structure for Population** (see [`examples/model_registry/`](../examples/model_registry/README.md)):
```
examples/model_registry/
├── model_cards/                     # Markdown model cards
│   ├── qwen-2.5-72b-instruct-q4.md
│   └── llama-3.1-70b-instruct.md
└── deployment_configs/              # JSON deployment configs
    ├── qwen-2.5-72b-instruct-q4.json
    └── llama-3.1-70b-instruct.json
```

The registry database (`--registry-db`) is created automatically.

**File Naming Convention**:
- Model cards: `{model_id}.md`
- Deployment configs: `{model_id}.json`
- The `model_id` must match between files

**Deployment Config Format**:
```json
{
  "huggingface_id": "Qwen/Qwen2.5-72B-Instruct",
  "engine": "vllm",
  "quantization": "Q4_K_M",
  "max_model_len": 32768,
  "memory_requirement_gb": 48,
  "max_concurrent_requests": 128,
  "avg_tokens_per_second": 85,
  "time_to_first_token_ms": 120,
  "endpoint_url": "http://gpu-node-1:8000/v1",
  "api_format": "openai"
}
```

**Integration with Agent Workflow**:

```python
from agent_framework.core import ModelRegistry
from agent_framework.components import ModelRecommender

# Initialize components
registry = ModelRegistry(db_path="./data/model_registry.db")

# Requirements, normally the `orchestration` block of a prompt builder's output
orchestration_requirements = {
    "model_requirements": {
        "required_capabilities": ["reasoning", "json_output"],
        "reasoning_depth": "advanced",
        "min_context_window": 16000
    },
    "execution_config": {"temperature": 0.3, "max_tokens": 2000},
    "metadata": {"prompt_version": "1.0.0", "method": "RICE", "estimated_tokens": 1500}
}

# Query registry for matching models
available_models = registry.query_models(
    orchestration_requirements["model_requirements"],
    top_n=5
)

# Use ModelRecommender to select optimal model (it may only choose from available_models)
recommender = ModelRecommender(llm_client, llm_parameters={"model": "my-served-model"})
recommendation = recommender.execute({
    "subtask_id": "task_1",
    "orchestration_requirements": orchestration_requirements,
    "available_models": available_models
})

print(f"Selected: {recommendation['recommendation']['selected_model']['model_id']}")
print(f"Temperature: {recommendation['recommendation']['execution_parameters']['temperature']}")
```

**Context Manager Support**:
```python
with ModelRegistry(db_path="./data/models.db") as registry:
    registry.add_model(model_metadata)
    models = registry.query_models(requirements)
# Automatically closed
```

**Best Practices**:

1. **Populate once, query many**: Load models at startup, query during execution
   ```python
   # At application startup
   registry = ModelRegistry(db_path="./data/models.db")
   # Query throughout application lifetime
   ```

2. **Keep metadata fresh**: Update models when capabilities change
   ```python
   registry.update_model("gpt-4", {
       "capability_scores": {"reasoning": 0.98}
   })
   ```

3. **Use appropriate top_n**: Balance between choice and LLM context
   ```python
   # For automated selection
   models = registry.query_models(reqs, top_n=3)  # Fewer choices

   # For human selection
   models = registry.query_models(reqs, top_n=10) # More options
   ```

4. **Adjust min_score for quality control**:
   ```python
   # Strict matching
   models = registry.query_models(reqs, top_n=5, min_score=0.8)

   # Permissive matching
   models = registry.query_models(reqs, top_n=5, min_score=0.5)
   ```

5. **Validate model metadata before adding**:
   ```python
   from agent_framework.components import ModelMetadataCurator

   # Use curator to validate and enrich metadata
   curator = ModelMetadataCurator(llm_client, llm_parameters={"model": "my-served-model"})
   curated = curator.execute({
       "model_id": "new-model",
       "raw_model_card": model_card_text,
       "deployment_config": deployment_config
   })

   # Add to registry
   if not curated["review_flags"]["needs_review"]:
       registry.add_model(curated)
   ```

**Example: Complete Model Registration Workflow**:

```python
# 1. Load model card and deployment config
with open("model_cards/qwen-2.5-72b.md") as f:
    model_card = f.read()

with open("deployment_configs/qwen-2.5-72b.json") as f:
    deployment_config = json.load(f)

# 2. Curate metadata using ModelMetadataCurator
curator = ModelMetadataCurator(llm_client, llm_parameters={"model": "my-served-model"})
curated_metadata = curator.execute({
    "model_id": "qwen-2.5-72b-q4",
    "huggingface_id": "Qwen/Qwen2.5-72B-Instruct",
    "raw_model_card": model_card,
    "deployment_config": deployment_config
})

# 3. Check review flags
if curated_metadata["review_flags"]["needs_review"]:
    print("⚠️  Model needs human review")
    print(f"Missing: {curated_metadata['review_flags']['missing_information']}")
    # Handle review process...

# 4. Add to registry
registry.add_model(curated_metadata)
print(f"Added {curated_metadata['model_id']} to registry")
print(f"Confidence: {curated_metadata['metadata']['confidence_score']}")

# 5. Verify registration
model = registry.get_model("qwen-2.5-72b-q4")
print(f"Capabilities: {model['capability_scores']}")
```

## Integrated Agent-Builder Components

The framework includes the components that `WorkflowEngine.build()` chains to turn a clarified task into a workflow definition. Each is a `PrebuiltAgentComponent` with its own input/output schema (`agent_framework/schemas/{name}_input_schema.json`, `..._output_schema.json`) and system prompt, so each validates its input, validates and corrects its output and reports execution metadata.

Their inputs are the outputs of the previous step, so the easiest way to run them together is `engine.build()` (see the [README](../README.md#using-the-workflow-builder)). To call one directly, pass input that matches its input schema:

| Component (`agent_framework.components`) | Required input | Produces |
|---|---|---|
| `TaskClarifier` | `user` (the request); run interactively with `execute_conversation()` | `task_specification`, `readiness_assessment`, `metadata` |
| `TaskDecomposer` | `task_description` (optional `user_context`) | `decomposition_analysis`, `execution_plan` (subtasks), `dependency_graph`, `metadata` |
| `DataContractDesigner` | `execution_plan` (from the decomposer), `task_context` (`task_name`, `task_description`, `clarification_history`) | `workflow_id`, `enriched_subtasks`, `data_contracts`, `validation_report` |
| `MethodRecommender` | `subtask_specification`: an enriched subtask from the designer | `analysis`, `recommendation` (`primary_method`, alternatives), `implementation_guidance`, `metadata` |
| `ToolSelector` | `subtask`, `method_recommendation`, `available_tools` | `subtask_id`, `selected_tools`, `max_tool_calls`, `selection_reasoning` |
| Prompt builders (`RicePromptBuilder`, `CreatePromptBuilder`, `ChainOfThoughtPromptBuilder`, `FewShotPromptBuilder`, `RtfPromptBuilder`, `ZeroShotPromptBuilder`, `ReactPromptBuilder`) | `subtask` (enriched subtask), `method_recommendation` (the whole method recommender output); optional `selected_tools`, `business_context`, ... | the prompt (structured `system_message`) and an `orchestration` block (model requirements, execution config, metadata) |
| `ModelRecommender` | `subtask_id`, `orchestration_requirements` (a prompt builder's `orchestration`), `available_models` (e.g. `ModelRegistry.list_models_for_recommender()`) | `recommendation` (`selected_model`, `execution_parameters`, reasoning) |
| `ModelMetadataCurator` | `model_id`, `raw_model_card`, `deployment_config` (optional `huggingface_id`) | curated registry entry (`capability_scores`, `basic_info`, `review_flags`, ...) |
| `WorkflowAssembler` | `workflow_context`, `subtask_packages` | an LLM-assembled `workflow_definition`. Not used by `build()`, which assembles deterministically in Python (`core/workflow_assembly.py`) and is the supported path; use it standalone (experiments, custom builders) and check its output with `engine.validate()` |

All prompt builders share one input schema (`universal_prompt_builder_input_schema.json`, referenced by each `{method}_prompt_builder_input_schema.json`).

**Prompt methods** (the method recommender's `primary_method` selects the builder):

1. **RICE** (Role, Instructions, Context, Examples) - structured extraction, transformation, classification
2. **CREATE** (Character, Request, Examples, Adjustments, Type, Extras) - complex generation, analysis
3. **Chain-of-Thought** - multi-step reasoning, transparent reasoning
4. **Few-Shot** - pattern matching, style replication, example-driven tasks
5. **RTF** (Role, Task, Format) - straightforward tasks with clear requirements
6. **Zero-Shot Direct** - simple, common, self-explanatory tasks
7. **ReAct** (Reasoning + Acting) - tool-using agents, iterative problem-solving

### Component Integration Example

Running the first steps by hand (each output feeds the next input):

```python
from openai import OpenAI
from agent_framework.core import PrebuiltAgentComponent

llm_client = OpenAI(base_url="http://localhost:1234/v1", api_key="not-needed")
params = {"model": "local-model"}

def component(name):
    return PrebuiltAgentComponent(name, llm_client, llm_parameters=params)

# Step 1: Decompose the task
decomposition = component("task_decomposer").execute({
    "task_description": "Analyze customer feedback and create report",
    "user_context": "E-commerce company"
})

# Step 2: Design data contracts; this enriches each subtask
contracts = component("data_contract_designer").execute({
    "execution_plan": decomposition["execution_plan"],
    "task_context": {
        "task_name": "Feedback report",
        "task_description": "Analyze customer feedback and create report",
        "clarification_history": []
    }
})

# Step 3: Per subtask, recommend a method and build the prompt
builders = {"RICE": "rice_prompt_builder", "CREATE": "create_prompt_builder"}
for subtask in contracts["enriched_subtasks"]:
    method = component("method_recommender").execute({"subtask_specification": subtask})
    primary = method["recommendation"]["primary_method"]
    builder = component(builders.get(primary, "zero_shot_prompt_builder"))
    prompt = builder.execute({"subtask": subtask, "method_recommendation": method})
    print(subtask["subtask_id"], primary, builder.get_execution_metadata().confidence)
```

### Component Metadata

Every component tracks metadata of its last execution:

```python
metadata = component.get_execution_metadata()

print(f"Attempts: {metadata.attempts}")
print(f"Confidence: {metadata.confidence}")
print(f"Tokens used: {metadata.total_tokens}")
print(f"Execution time: {metadata.execution_time_ms}ms")

if metadata.requires_human_review:
    print("⚠️  Low confidence - human review recommended")
```

## Schema Design Guidelines

### Input Schemas

Define minimal required fields to reduce token usage:

```json
{
  "$schema": "http://json-schema.org/draft-07/schema#",
  "type": "object",
  "required": ["task_description"],
  "properties": {
    "task_description": {
      "type": "string",
      "minLength": 10
    },
    "user_context": {
      "type": "string"
    }
  }
}
```

### Output Schemas

Enforce structure for downstream consumption:

```json
{
  "$schema": "http://json-schema.org/draft-07/schema#",
  "type": "object",
  "required": ["result", "confidence"],
  "properties": {
    "result": {"type": "string"},
    "confidence": {
      "type": "number",
      "minimum": 0,
      "maximum": 1
    }
  }
}
```

### Using `$ref` for Composition

Extract common patterns to reduce duplication. This is especially useful for shared schemas:

```json
// universal_prompt_builder_input_schema.json (shared base schema)
{
  "type": "object",
  "required": ["subtask", "method_recommendation"],
  "properties": {
    "subtask": {...},
    "method_recommendation": {...}
  }
}

// rice_prompt_builder_input_schema.json (references universal)
{
  "$schema": "http://json-schema.org/draft-07/schema#",
  "$ref": "universal_prompt_builder_input_schema.json",
  "title": "RICE Prompt Builder Input Schema",
  "description": "References the universal prompt builder input schema."
}
```

**Benefits**:
- All 7 prompt builders share the same input schema via $ref
- Updates to universal schema automatically apply to all builders
- Each component maintains its own explicit input schema file
- SchemaLoader automatically resolves all `$ref` pointers before validation

**Note**: SchemaLoader automatically resolves all `$ref` pointers before sending to LLM.

### Common Schema Components

The framework includes a `schemas/common/` directory with reusable schema components to eliminate duplication and ensure consistency:

#### 1. **enums.json** - Common Enumerations
Centralized definitions for all enumerated values with schema alignment across components:

**Model Capability Enums** (aligned across model-metadata-curator, model-recommender, and orchestration):
- `capability_dimension`: Full list of scorable model capabilities (reasoning, code_generation, creative_writing, mathematical, instruction_following, json_output, multilingual, factual_accuracy, long_context, vision_understanding, ocr_quality, audio_understanding, video_understanding, image_generation, audio_generation, video_generation)
- `model_capability`: Capabilities for requirements and filtering (includes all capability_dimension values plus function_calling, tool_use, streaming)
- `domain_tag`: Domain expertise tags (general, code, reasoning, math, science, creative, chat, instruction, function_calling, multilingual, specialized, vision, multimodal, ocr, audio, video, image_generation, audio_generation, video_generation)

**Task and Method Enums**:
- `complexity_level`: low, medium, high (consolidated from two variants)
- `reasoning_depth`: basic, intermediate, advanced, expert (consolidated from two variants)
- `prompt_method`: RICE, CREATE, Chain-of-Thought, Few-Shot, RTF, Zero-Shot Direct, ReAct
- `prompt_method_extended`: Includes additional methods (Tree-of-Thoughts, Self-Consistency, Meta-Prompting, etc.)
- `task_category`: extraction, generation, transformation, analysis, classification, decision, creative, conversation, research, unknown

**Quality and Execution Enums**:
- `confidence_level`: high, medium, low
- `confidence_score`: 0.0-1.0 (numerical)
- `structured_output_type`: json_schema, json_mode, none
- `performance_speed`: fast, medium, slow
- `quality_level`: excellent, good, fair, low
- `error_handling_strategy`: retry, skip, fallback, escalate, fail

**Usage Example**:
```json
{
  "complexity": {
    "$ref": "common/enums.json#/$defs/complexity_level"
  },
  "required_capabilities": {
    "type": "array",
    "items": {
      "$ref": "common/enums.json#/$defs/model_capability"
    }
  }
}
```

#### 2. **confidence.json** - Confidence Patterns
Reusable confidence and reasoning patterns:
- `confidence_with_reasoning`: Combines confidence level with reasoning array
- `confidence_score_with_reasoning`: Numerical confidence with explanation
- `simple_confidence`: Direct reference to confidence level enum
- `simple_confidence_score`: Direct reference to confidence score (0.0-1.0)

#### 3. **metadata.json** - Metadata Patterns
Standard metadata structures:
- `timestamp`: ISO 8601 date-time
- `semantic_version`: Version pattern (e.g., "1.0.0")
- `tags`: Array of categorization tags
- `analysis_metadata`: For analysis components (timestamp + version)
- `prompt_metadata`: For generated prompts (version, method, tokens, complexity, etc.)
- `workflow_metadata`: For workflow tracking (request_id, workflow_id, environment, etc.)

#### 4. **subtask.json** - Subtask Specification
Complete subtask package definition:
- `subtask_package`: Full specification including task_id, name, description, inputs, outputs, dependencies, constraints, success_criteria, error_conditions, domain, priority, expected_duration

**Usage in universal_prompt_builder_input_schema.json**:
```json
{
  "subtask": {
    "$ref": "common/subtask.json#/$defs/subtask_package"
  }
}
```

#### 5. **data_contract.json** - Data Contract Patterns
Input/output contract specifications:
- `data_source`: Source specification with 'from', 'description', 'optional'
- `input_contract`: Sources mapping + JSON schema
- `output_contract`: Schema + consumed_by + is_final_output
- `data_contract`: Complete contract with input and output

#### 6. **orchestration.json** - Orchestration Configuration
Runtime execution configuration with unified model requirements:

**Unified Model Requirements Schema** (referenced by method_recommendation.json and used across the framework):
- `model_requirements`: Complete model selection criteria including:
  - `suggested_model`: Optional specific model identifier
  - `required_capabilities`: Array of must-have model capabilities (using model_capability enum)
  - `optional_capabilities`: Array of nice-to-have capabilities
  - `reasoning_depth`: Required reasoning level (basic/intermediate/advanced/expert)
  - `complexity_level`: Task complexity (low/medium/high)
  - `min_context_window`: Minimum context window size (2048-200000 tokens)
  - `structured_output`: Type of structured output (json_schema/json_mode/none)
  - `structured_output_required`: Boolean flag for mandatory structured output
  - `domain_tags`: Relevant domain tags for model filtering

**Other Definitions**:
- `execution_config`: Temperature, max_tokens, stop_sequences, seed
- `validation_rule`: Runtime validation rules
- `error_handling_config`: Strategy, max retries (after the first attempt), fallback node, escalation handler
- `quality_requirements`: Validation rules + error handling
- `orchestration`: Complete configuration (used by ALL prompt builder output schemas)

**Usage in prompt builder outputs**:
```json
{
  "orchestration": {
    "$ref": "common/orchestration.json#/$defs/orchestration"
  },
  "model_requirements": {
    "$ref": "common/orchestration.json#/$defs/model_requirements"
  }
}
```

**Schema Alignment Benefits**:
- Model capability enums match between model-metadata-curator output and model-recommender input
- Unified model_requirements schema ensures consistency across method_recommendation and orchestration
- Domain tags align with capability dimensions for better model filtering
- All schemas reference the same enum definitions, eliminating mismatches

#### 7. **method_recommendation.json** - Method Recommendation Patterns
Method recommendation structures:
- `alternative_method`: Alternative method with when_to_use
- `tool_requirement`: Tool specification with name, purpose, required, configuration
- `reasoning_requirements`: Boolean flags for reasoning characteristics
- `model_requirements`: References unified schema from orchestration.json
- `execution_parameters`: Recommended temperature, max_tokens, top_p
- `method_recommendation`: Complete recommendation with reasoning, confidence, alternatives, tools, model_requirements, and execution_parameters

**Usage in universal_prompt_builder_input_schema.json**:
```json
{
  "method_recommendation": {
    "$ref": "common/method_recommendation.json#/$defs/method_recommendation"
  }
}
```

**Note**: The `model_requirements` definition in this schema now references the unified `model_requirements` from `orchestration.json` to ensure consistency across all components.

### Benefits of Common Schemas

1. **No Duplication**: Enums and complex structures defined once, referenced everywhere
2. **Consistency**: Changes to common patterns automatically propagate to all schemas
3. **Maintainability**: Update enum values in one place instead of 10+ files
4. **Type Safety**: Same enum values everywhere prevent typos and mismatches
5. **Smaller Schemas**: Individual schema files are more concise and focused
6. **Clear Dependencies**: $ref makes it explicit which common components are used

## Prompt Engineering Best Practices

### System Prompts

Define role, constraints, and output format:

```markdown
# Component Name

You are a specialized assistant for [specific task].

## Your Task

[Clear description of what the component does]

## Output Format

You MUST respond with ONLY valid JSON matching this schema:

[Include key schema constraints inline]

## Critical Rules

1. Output valid JSON only - no markdown, no explanations
2. [Specific constraint 1]
3. [Specific constraint 2]
```

### User Templates

Components send the system prompt, the input data and the schema guidance; they don't use user templates. For your own calls, render a template with `PromptLoader.render_prompt(template, variables)`:

```markdown
Task Description:
{task_description}

Context:
{user_context:No additional context provided}

Please analyze this task and provide your response in JSON format.
```

### Token Efficiency

- Keep system prompts concise but complete
- Use examples sparingly (1-2 max)
- Let schemas enforce structure (don't repeat schema in prompt)
- Use markdown for readability, JSON for data

## Testing

### Running Tests

```bash
# Ensure development dependencies are installed
uv pip install -e ".[dev]"

# Run all tests (pyproject.toml adds -v and coverage reports)
pytest

# Run specific test file
pytest agent_framework/tests/test_schema_loader.py

# Without coverage, quieter
pytest -q --no-cov
```

### Writing Tests for Components

`AgentComponent` accepts any object with a callable `chat.completions.create`, so a test double only needs that method:

```python
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

from agent_framework.core import AgentComponent


def make_client(reply: dict) -> MagicMock:
    client = MagicMock()
    message = SimpleNamespace(content=json.dumps(reply), tool_calls=None)
    response = SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)
    client.chat.completions.create.return_value = response
    return client


def test_component_execution():
    component = AgentComponent(
        input_schema={"type": "object", "properties": {"input": {"type": "string"}}},
        output_schema={"type": "object", "required": ["result"],
                       "properties": {"result": {"type": "string"}}},
        system_prompt="Return the result.",
        llm_client=make_client({"result": "test"}),
    )
    assert component.execute({"input": "test"}) == {"result": "test"}
```

[`examples/fake_llm.py`](../examples/fake_llm.py) has reusable stand-ins (`scripted_llm`, `schema_llm`) for whole workflows.

## Agent Workflow Execution

`AgentComponent` instances with different data contracts and prompts can be chained by hand. For dependencies, branching, parallelism, error handling and run history, define a workflow and run it with the `WorkflowEngine` instead (see the [README](../README.md#workflow-execution)). Pass `llm_parameters={"model": ...}` to each component to choose the model; the example leaves it out for brevity.

### Workflow Chaining Example

```python
from agent_framework.core import AgentComponent
from openai import OpenAI

# Setup
llm_client = OpenAI(base_url="http://localhost:1234/v1", api_key="not-needed")

# Step 1: Extract entities from text
extractor = AgentComponent(
    llm_client=llm_client,
    input_schema={
        "type": "object",
        "required": ["text"],
        "properties": {"text": {"type": "string"}}
    },
    output_schema={
        "type": "object",
        "required": ["entities"],
        "properties": {
            "entities": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["name", "type"],
                    "properties": {
                        "name": {"type": "string"},
                        "type": {"type": "string"}
                    }
                }
            }
        }
    },
    system_prompt="Extract all named entities from the text. Return as JSON."
)

# Step 2: Classify entities
classifier = AgentComponent(
    llm_client=llm_client,
    input_schema={
        "type": "object",
        "required": ["entities"],
        "properties": {
            "entities": {"type": "array"}
        }
    },
    output_schema={
        "type": "object",
        "required": ["classifications"],
        "properties": {
            "classifications": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["entity", "category", "confidence"],
                    "properties": {
                        "entity": {"type": "string"},
                        "category": {"type": "string"},
                        "confidence": {"type": "number"}
                    }
                }
            }
        }
    },
    system_prompt="Classify each entity by category. Return as JSON."
)

# Step 3: Generate summary
summarizer = AgentComponent(
    llm_client=llm_client,
    input_schema={
        "type": "object",
        "required": ["classifications"],
        "properties": {"classifications": {"type": "array"}}
    },
    output_schema={
        "type": "object",
        "required": ["summary"],
        "properties": {"summary": {"type": "string"}}
    },
    system_prompt="Generate a concise summary of the classified entities. Return as JSON."
)

# Execute workflow
text = "Apple Inc. announced a new product in Cupertino, California."

# Chain execution with data passing
extraction_result = extractor.execute({"text": text})
classification_result = classifier.execute(extraction_result)
summary_result = summarizer.execute(classification_result)

print(f"Final summary: {summary_result['summary']}")

# Check confidence at each step
print(f"Extraction confidence: {extractor.get_execution_metadata().confidence}")
print(f"Classification confidence: {classifier.get_execution_metadata().confidence}")
print(f"Summary confidence: {summarizer.get_execution_metadata().confidence}")
```

### Benefits for Agent Workflows

1. **No File Dependencies**: Define schemas and prompts inline for dynamic workflows
2. **Runtime Configuration**: Create component instances on-the-fly with different configurations
3. **Type Safety**: Each workflow step is validated against its data contract
4. **Automatic Retries**: Failed validations trigger progressive schema guidance
5. **Confidence Tracking**: Monitor quality at each workflow step
6. **Standard Implementation**: All components use the same execution pipeline

### Dynamic Workflow Generation

To generate a workflow from a task description, use the workflow builder rather than wiring components by hand: `engine.build(clarified_task)` decomposes the task, designs data contracts, picks a prompt method, tools and model per subtask, and returns a validated workflow definition that `engine.execute()` can run. See [Using the Workflow Builder](../README.md#using-the-workflow-builder) and [`examples/build_workflow.py`](../examples/build_workflow.py).

## Advanced Usage

### Custom Component Extension

Extend `AgentComponent` for specialized behavior:

```python
from agent_framework.core import AgentComponent

class CustomComponent(AgentComponent):
    """Component with custom pre/post processing."""

    def execute(self, input_data):
        # Custom pre-processing
        processed = self.preprocess(input_data)

        # Use standard validation pipeline
        result = super().execute(processed)

        # Custom post-processing
        return self.postprocess(result)

    def preprocess(self, data):
        # Transform input before validation
        return data

    def postprocess(self, data):
        # Transform output after validation
        return data
```

### Custom LLM Integration

`AgentComponent` (and the `WorkflowEngine`) accept any client whose `chat.completions.create` is compatible with the OpenAI SDK (the `ChatCompletionsClient` protocol in `agent_framework.core`): `openai.OpenAI`, `openai.AzureOpenAI`, or a wrapper around one that adds retries, caching or tracing. Requests pass `timeout=` to `create`, so a wrapper must forward it. Any other object raises `TypeError`. Any server with an OpenAI-compatible API works by pointing the client at it (`OpenAI(base_url=..., api_key=...)`); for other APIs, put an OpenAI-compatible proxy in front of them.

## Integration with LM Studio

### Setup

1. Start LM Studio and load model (qwq-32b-preview or gptoss)
2. Enable API server (default: http://localhost:1234)
3. Configure OpenAI-compatible client:

```python
from openai import OpenAI

llm_client = OpenAI(
    base_url="http://localhost:1234/v1",
    api_key="not-needed"
)

# Test connection
response = llm_client.chat.completions.create(
    model="local-model",
    messages=[{"role": "user", "content": "Hello"}]
)
print(response.choices[0].message.content)
```

### Model Configuration

Name the loaded model and limit the response length through `llm_parameters`, for example for a 20k context window:

```python
from agent_framework.core import PrebuiltAgentComponent

component = PrebuiltAgentComponent(
    "task_decomposer",
    llm_client,
    llm_parameters={
        "model": "local-model",   # the model identifier shown by LM Studio
        "temperature": 0.7,       # Balanced creativity
        "max_tokens": 4096,       # Limit response length
    },
)
```

## Troubleshooting

### Schema Validation Errors

**Problem**: `SchemaReferenceError` when loading schema

**Solution**: Make `$ref` paths relative to the file that contains them (a schema in `common/` refers to a sibling as `"fields.json"`), and check that any `#/...` pointer exists in the target file:
```json
{"$ref": "common/metadata.json"}  // Correct
{"$ref": "/common/metadata.json"} // Incorrect
```

### Prompt Not Found

**Problem**: `FileNotFoundError` when loading prompt

**Solution**: Verify directory structure:
```bash
prompts/
└── component_name/
    ├── system.md   # Not system.txt or System.md
```

### LLM Returns Invalid JSON

**Problem**: Component exhausts retries with JSON parse errors

**Solution**:
1. Strengthen system prompt instructions ("Output ONLY valid JSON")
2. Add JSON examples to system prompt
3. Increase max_retries
4. Check LLM temperature (lower = more consistent)

### Low Confidence Scores

**Problem**: Components frequently require human review

**Solution**:
1. Review validation errors - schema may be too strict
2. Improve prompt clarity
3. Provide examples in system prompt
4. Adjust confidence threshold in application logic

## Performance Optimization

### Schema Caching

Preload schemas at startup:

```python
schema_loader = SchemaLoader("./agent_framework/schemas")
schema_loader.preload_schemas([
    "task_decomposer_input_schema",
    "task_decomposer_output_schema",
    "task_clarifier_output_schema"
])
```

### Prompt Caching

Prompts are automatically cached on first load. Clear during development:

```python
from agent_framework.core import PromptLoader

loader = PromptLoader("./prompts")

# After updating prompts
loader.clear_cache()
```

### Concurrent Execution

Components keep no state between executions except the metadata of the last one, so create one instance per thread (or per call) to keep that metadata separate:

```python
from concurrent.futures import ThreadPoolExecutor

def process_task(task_data):
    decomposer = PrebuiltAgentComponent("task_decomposer", llm_client, llm_parameters=params)
    return decomposer.execute(task_data)

with ThreadPoolExecutor(max_workers=4) as executor:
    results = executor.map(process_task, task_list)
```

## Design Decisions & Trade-offs

### Why Two-Phase Resolution?

**Decision**: Resolve all `$ref` pointers before sending to LLM

**Rationale**:
- LLMs don't understand JSON Schema `$ref` syntax
- Fully resolved schemas ensure validation consistency
- Reduces prompt token usage by sending minimal, resolved definitions

**Trade-off**: Larger schemas in memory, but enables cleaner prompts

### Why Automatic Retry?

**Decision**: Retry with correction prompt on validation failure

**Rationale**:
- LLMs occasionally produce malformed JSON or violate constraints
- Correction prompts significantly improve success rate
- Graceful degradation maintains data integrity

**Trade-off**: Increased latency and token usage, but higher reliability

### Why Stateless Components?

**Decision**: Components don't persist state between executions

**Rationale**:
- Easier testing and debugging
- Supports parallel execution
- Clear separation of concerns (orchestration handles state)

**Trade-off**: Execution metadata must be explicitly retrieved

## Contributing

### Adding New Components

A new bundled component needs:

1. Input/output schemas `schemas/{name}_input_schema.json` and `schemas/{name}_output_schema.json`
2. A system prompt `prompts/{name}/system.md` (optionally `correction.md`)
3. The name added to `AvailablePrebuiltComponents` in `core/prebuilt_agent_component.py`
4. A `PrebuiltAgentComponent` subclass in `components/{name}.py`, exported from `components/__init__.py`
5. Tests in `tests/`

For a component that only your application uses, `PrebuiltAgentComponent` with your own `SchemaLoader` and `PromptLoader` (or `AgentComponent` with your own schemas and prompt) is enough (see [Option B](#option-b-bundled-components-and-prebuiltagentcomponent)).

### Code Quality Standards

- `ruff check . && ruff format --check .` must pass (lint and formatting, line length 100)
- `mypy agent_framework` must pass (strict type checking)
- Write docstrings (Google style)
- Add tests for new behavior; CI runs the suite on Python 3.11–3.14

## License

Apache License 2.0; see [LICENSE](../LICENSE).

## Support

For issues, questions, or contributions, please [file an issue](https://github.com/mn567250/agent-framework/issues).
