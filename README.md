# Agent Framework Core Infrastructure

A robust Python framework for building LLM-based agents with automatic validation, error handling, and retry logic. Designed for on-premise deployment with local LLMs (qwq-32b-preview, gptoss via LM Studio) with strict token efficiency requirements.

## Architecture Overview

The framework provides six core infrastructure components:

1. **Schema Management** (Modular Architecture):
   - **SchemaLoader**: Loads JSON schemas from directory and resolves $ref references
   - **SchemaValidator**: Validates data and extracts schema constraints, required fields, and data types
   - **SchemaComparator**: Compares input/output schemas to identify shared and derived fields
   - **SchemaManager**: Unified facade providing backward-compatible API for all schema operations
   - **SchemaGuidance**: Generates human-readable schema guidance at three detail levels (simple, enhanced, full)
2. **PromptLoader**: Instance-based prompt management with thread-safe caching and variable substitution
3. **BaseLLMComponent**: Abstract base class for building validated LLM components
4. **NoSQLEngine**: Generic database interface for persistent storage of JSON data
5. **ModelRegistry**: Intelligent model metadata storage and capability-based querying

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
├── core/
│   ├── __init__.py
│   ├── schema_manager.py       # Schema loading and validation
│   ├── schema_loader.py        # Schema loading with $ref resolution
│   ├── schema_validator.py     # Schema validation and constraint extraction
│   ├── schema_comparator.py    # Schema comparison for transformations
│   ├── schema_utils.py         # Schema utility functions
│   ├── schema_guidance.py      # Human-readable schema guidance generation
│   ├── prompt_loader.py        # Prompt template management
│   ├── base_component.py       # Base class for LLM components
│   ├── nosql_engine.py         # Generic NoSQL database interface
│   └── model_registry.py       # Model metadata registry with capability matching
├── schemas/                    # JSON schema library (using $ref for composition)
│   ├── common/                 # Reusable schema components
│   │   ├── enums.json          # Common enumerations (complexity, methods, capabilities)
│   │   ├── confidence.json     # Confidence and reasoning patterns
│   │   ├── metadata.json       # Metadata patterns (timestamps, versions, workflow tracking)
│   │   ├── subtask.json        # Subtask specification schema
│   │   ├── data_contract.json  # Data contract patterns (input/output contracts)
│   │   ├── orchestration.json  # Orchestration configuration (model requirements, execution config)
│   │   └── method_recommendation.json  # Method recommendation patterns
│   ├── universal_prompt_builder_input_schema.json  # Shared by all prompt builders
│   ├── task_decomposer_input.json
│   ├── task_decomposer_output.json
│   ├── rice_prompt_builder_input_schema.json       # $ref to universal
│   ├── rice_output_schema.json
│   └── ...
├── prompts/                    # Prompt template library
│   ├── task_decomposer/
│   │   └── system.md
│   ├── data_contract_designer/
│   │   └── system.md
│   ├── rice_prompt_builder/
│   │   └── system.md
│   └── ...
├── components/                 # Concrete component implementations
│   ├── __init__.py
│   ├── task_decomposer.py
│   ├── data_contract_designer.py
│   ├── model_metadata_curator.py
│   ├── model_recommender.py
│   ├── method_recommender.py
│   ├── base_prompt_builder.py          # Base class for all prompt builders
│   ├── rice_prompt_builder.py          # Individual prompt builder files
│   ├── create_prompt_builder.py
│   ├── chain_of_thought_prompt_builder.py
│   ├── few_shot_prompt_builder.py
│   ├── rtf_prompt_builder.py
│   ├── zero_shot_prompt_builder.py
│   └── react_prompt_builder.py
├── scripts/                    # Utility scripts
│   ├── __init__.py
│   └── populate_model_registry.py  # Populate registry from model cards
├── tests/                      # Comprehensive test suite
│   ├── test_schema_manager.py
│   ├── test_schema_loader.py
│   ├── test_schema_validator.py
│   ├── test_schema_comparator.py
│   ├── test_schema_utils.py
│   ├── test_schema_guidance.py
│   ├── test_prompt_loader.py
│   ├── test_base_component.py
│   ├── test_nosql_engine.py
│   └── test_model_registry.py
├── requirements.txt
└── README.md
```

## Installation

```bash
# Install dependencies
pip install -r requirements.txt

# For development (with testing)
pip install -r requirements.txt
pip install pytest pytest-cov
```

## Quick Start

### 1. Schema Management

```python
from agent_framework.core import SchemaManager

# Initialize schema manager
schema_manager = SchemaManager("./agent_framework/schemas")

# Load and resolve a schema
schema = schema_manager.get_resolved_schema("task_decomposer_output")

# Validate data
data = {
    "decomposition_analysis": {...},
    "execution_plan": {...},
    # ...
}

is_valid, errors = schema_manager.validate(data, "task_decomposer_output")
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
template = prompt_loader.load_prompt("task_decomposer", "user_template")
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

#### Option A: Direct Usage (NEW - No Subclassing Required!)

Perfect for agent workflows where you want to chain components dynamically:

```python
from agent_framework.core import BaseLLMComponent
from openai import OpenAI

# Setup
llm_client = OpenAI(base_url="http://localhost:1234/v1", api_key="not-needed")

# Create and execute component in one go!
component = BaseLLMComponent(
    component_name="data_analyzer",
    llm_client=llm_client,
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
- Full access to all BaseLLMComponent features (validation, retry, etc.)

#### Option B: Traditional Subclassing (Recommended for Reusable Components)

For components you'll use repeatedly, create a subclass:

```python
from typing import Any
from agent_framework.core import BaseLLMComponent, SchemaManager

class TaskDecomposer(BaseLLMComponent):
    """Decomposes complex tasks into subtask workflows.

    Follows standard conventions:
    - Input schema: task_decomposer_input.json
    - Output schema: task_decomposer_output.json
    - System prompt: prompts/task_decomposer/system.md
    """

    def __init__(self, schema_manager: SchemaManager, llm_client: Any):
        super().__init__(
            component_name="task_decomposer",
            llm_client=llm_client,
            schema_manager=schema_manager,
            max_retries=3
        )

    # Optional: Override schema names (default: {component_name}_input_schema)
    def get_input_schema_name(self) -> str:
        return "task_decomposer_input"

    def get_output_schema_name(self) -> str:
        return "task_decomposer_output"

    # That's it! No need to override prepare_prompt()
    # The default implementation automatically:
    # 1. Loads system prompt from prompts/task_decomposer/system.md
    # 2. Formats input data as JSON for the user prompt
    # 3. Validates input/output against the specified schemas
```

**Key Simplifications:**
- No need to override `prepare_prompt()` - convention-based loading handles it
- No need to import `load_prompt` - handled automatically
- Schema names auto-generated if not overridden
- Just define component and you're done!

### 4. Using Components

```python
from agent_framework.core import SchemaManager
from agent_framework.components import TaskDecomposer
from openai import OpenAI

# Setup
schema_manager = SchemaManager("./agent_framework/schemas")

# Configure LLM client (LM Studio with OpenAI-compatible API)
llm_client = OpenAI(
    base_url="http://localhost:1234/v1",
    api_key="not-needed"  # LM Studio doesn't require API key
)

# Create component
decomposer = TaskDecomposer(schema_manager, llm_client)

# Execute with automatic validation
input_data = {
    "task_description": "Analyze Q4 sales and create executive report",
    "user_context": "E-commerce company, 50k products"
}

try:
    result = decomposer.execute(input_data)
    metadata = decomposer.get_execution_metadata()

    print(f"Success! Confidence: {metadata['confidence']}")
    print(f"Attempts: {metadata['attempts']}")

    if metadata['requires_human_review']:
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

The schema management system has been refactored with clear separation of concerns into three specialized classes, with SchemaManager acting as a unified facade:

#### SchemaLoader

**Purpose**: Loads JSON schemas from disk and resolves $ref references.

**Key Features**:
- Thread-safe caching of loaded and resolved schemas
- Automatic $ref resolution for schema composition
- Support for nested and external schema references

**Methods**:
- `load_schema(name)`: Load raw schema from file
- `get_resolved_schema(name)`: Get fully resolved schema (all `$ref` expanded)
- `preload_schemas(names)`: Preload multiple schemas
- `clear_cache()`: Clear schema cache

**Example**:
```python
from agent_framework.core import SchemaLoader

loader = SchemaLoader("./schemas")
raw_schema = loader.load_schema("task_decomposer_output")
resolved_schema = loader.get_resolved_schema("task_decomposer_output")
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

#### SchemaManager (Unified Facade)

**Purpose**: Provides a unified, backward-compatible API for all schema operations.

The SchemaManager acts as a facade that delegates to the specialized classes, maintaining full backward compatibility with existing code while exposing the modular architecture.

**Composition**:
```python
from agent_framework.core import SchemaManager

manager = SchemaManager("./schemas")

# Access specialized components directly
manager.loader      # SchemaLoader instance
manager.validator   # SchemaValidator instance
manager.comparator  # SchemaComparator instance
```

**Methods** (delegated to specialized classes):
- `load_schema(name)`: Load raw schema from file
- `get_resolved_schema(name)`: Get fully resolved schema (all `$ref` expanded)
- `validate(data, schema_name)`: Validate data against named schema
- `validate_with_schema(data, schema)`: **[STATIC METHOD]** Validate against schema object
- `preload_schemas(names)`: Preload multiple schemas
- `clear_cache()`: Clear schema cache
- `extract_constraints(schema_name)`: Extract validation constraints
- `extract_required_fields(schema_name)`: Extract required fields
- `extract_data_types(schema_name)`: Extract field data types
- `find_identical_fields(input_name, output_name)`: Find shared fields
- `find_derived_fields(input_name, output_name)`: Find derived fields
- `get_transformation_summary(input_name, output_name)`: Get transformation summary

**Example (Backward-Compatible)**:
```python
from agent_framework.core import SchemaManager

# Works exactly like before
manager = SchemaManager("./schemas")
schema = manager.get_resolved_schema("task_decomposer_output")
is_valid, errors = manager.validate(data, "task_decomposer_output")

# New functionality available
constraints = manager.extract_constraints("task_decomposer_output")
required = manager.extract_required_fields("task_decomposer_output")
identical = manager.find_identical_fields(
    "task_decomposer_input",
    "task_decomposer_output"
)
```

**Runtime Validation (Static Method)**:

The `validate_with_schema()` method is a static method, allowing validation without instantiating a SchemaManager:

```python
# Define schema directly
schema = {
    "type": "object",
    "required": ["name", "age"],
    "properties": {
        "name": {"type": "string"},
        "age": {"type": "number", "minimum": 0}
    }
}

# Validate without SchemaManager instance
data = {"name": "Alice", "age": 30}
is_valid, errors = SchemaManager.validate_with_schema(data, schema)

if not is_valid:
    print(f"Validation errors: {errors}")
```

**Benefits of Refactored Architecture**:

1. **Separation of Concerns**: Each class has a single, well-defined responsibility
2. **Testability**: Individual components can be tested in isolation (93-95% code coverage)
3. **Flexibility**: Use specialized classes directly when you don't need the full SchemaManager
4. **Maintainability**: Changes to one aspect (loading, validation, comparison) don't affect others
5. **Backward Compatibility**: Existing code continues to work without modification
6. **Type Safety**: Clear interfaces and static methods for better IDE support

**Error Handling**:
- `FileNotFoundError`: Schema file doesn't exist
- `json.JSONDecodeError`: Invalid JSON in schema file
- `RefResolutionError`: Cannot resolve `$ref` pointer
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
from agent_framework.core import BaseLLMComponent, SchemaGuidance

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

component = BaseLLMComponent(
    component_name="analyzer",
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
│   ├── system.md          # System prompt
│   ├── user_template.md   # User prompt template
│   └── ...
```

**Example**:
```python
from agent_framework.core import PromptLoader

# Initialize loader
loader = PromptLoader("./prompts")

# Load prompts
system_prompt = loader.load_prompt("task_decomposer", "system")
template = loader.load_prompt("task_decomposer", "user_template")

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

### BaseLLMComponent

**Base class** (no longer abstract!) providing validation pipeline and retry logic with convention-based approach and support for direct instantiation.

**Key Enhancement**: BaseLLMComponent can now be used directly without subclassing, making it perfect for executing agent workflows by chaining multiple instances with different data contracts and prompts.

**Instantiation Options**:

1. **Direct Usage with Schemas and Prompt** (NEW):
```python
from agent_framework.core import BaseLLMComponent

# Define schemas and prompt directly
component = BaseLLMComponent(
    component_name="data_processor",
    llm_client=llm_client,
    input_schema={"type": "object", "required": ["data"]},
    output_schema={"type": "object", "required": ["result"]},
    system_prompt="Process the input data and return structured results."
)

# Execute immediately - no subclassing needed!
result = component.execute({"data": "..."})
```

2. **Traditional with SchemaManager and Prompt Directory**:
```python
component = BaseLLMComponent(
    component_name="my_component",
    llm_client=llm_client,
    schema_manager=schema_manager,
    prompt_directory="./prompts/"
)
```

3. **Mixed Mode** (schemas from SchemaManager, custom prompt):
```python
component = BaseLLMComponent(
    component_name="my_component",
    llm_client=llm_client,
    schema_manager=schema_manager,
    system_prompt="Custom prompt without file"
)
```

**Optional Methods** (for subclasses):
- `get_input_schema_name()`: Override to customize input schema name (default: `{component_name}_input_schema`)
- `get_output_schema_name()`: Override to customize output schema name (default: `{component_name}_output_schema`)
- `apply_custom_correction()`: Implement programmatic correction logic before LLM retry

**Automatic Convention-Based Behavior**:
- System prompts loaded from `prompts/{component_name}/system.md`
- Input data automatically formatted as JSON for user prompts
- Input/output validation against specified schemas
- Automatic retry with correction prompts on validation failure

**No Longer Needed** (handled automatically):
- ~~`prepare_prompt()`~~ - Use default implementation
- ~~`_load_system_prompt()`~~ - Handled by conventions
- ~~`_format_json_user_prompt()`~~ - Handled automatically

**Execution Pipeline**:
1. Validate input (fail fast if invalid)
2. Prepare prompts via `prepare_prompt()`
3. Call LLM with prompts
4. Parse response to JSON
5. Validate output against schema
6. **If validation fails**: Retry with correction prompt (up to max_retries)
7. Return validated output with metadata

**Retry Strategy**:
- **Attempt 1**: Use component's prompts
- **Attempts 2-N**: Use correction prompt with validation errors and schema
- **Confidence scoring**: 1.0 - (attempts - 1) × 0.2
- **Human review flag**: Triggered when confidence < 0.7

**Execution Metadata**:
```python
{
    "component": "task_decomposer",
    "attempts": 2,
    "confidence": 0.8,
    "validation_errors": [...],
    "input_valid": true,
    "output_valid": true,
    "requires_human_review": false,
    "total_tokens": 2847,
    "execution_time_ms": 1523
}
```

### Custom Correction Methods (Output-Transformer Pattern)

The `BaseLLMComponent` includes a powerful **Output-Transformer pattern** that allows components to customize how invalid outputs are corrected. This provides three levels of customization:

#### 1. Custom Correction System Prompt

Override `get_correction_system_prompt()` to customize the instructions given to the LLM during correction:

```python
class MyComponent(BaseLLMComponent):
    def get_correction_system_prompt(self) -> str:
        base = super().get_correction_system_prompt()
        return base + "\n\nAdditional rule: Always ensure dates are in ISO 8601 format."
```

#### 2. Custom Correction User Prompt

Override `get_correction_user_prompt()` to customize how errors and schema are presented:

```python
class MyComponent(BaseLLMComponent):
    def get_correction_user_prompt(self, invalid_output, errors, schema):
        base = super().get_correction_user_prompt(invalid_output, errors, schema)
        return f"PRIORITY: Fix required fields first!\n\n{base}"
```

#### 3. Apply Custom Correction Logic

Override `apply_custom_correction()` to implement specialized correction strategies that run *before* calling the LLM:

```python
class MyComponent(BaseLLMComponent):
    def apply_custom_correction(self, invalid_output, errors, schema):
        # Try simple programmatic fix first
        if any("confidence" in str(e) for e in errors):
            try:
                data = json.loads(invalid_output)
                data["confidence"] = 0.5  # Add default confidence
                return json.dumps(data)
            except:
                pass
        # Return None to fall back to default LLM-based correction
        return None
```

**Benefits**:
- **Token efficiency**: Simple fixes don't require LLM calls
- **Domain-specific rules**: Enforce business logic during correction
- **Faster recovery**: Programmatic fixes are instant
- **Flexible fallback**: Returns `None` to use default correction

### Convention-Based Simplification

The framework now follows a strict **convention over configuration** approach, dramatically reducing boilerplate:

#### Minimal Component Implementation

Components only need to specify schema names - everything else is automatic:

```python
from typing import Any
from agent_framework.core import BaseLLMComponent, SchemaManager

class MyComponent(BaseLLMComponent):
    """Example minimal component."""

    def __init__(self, schema_manager: SchemaManager, llm_client: Any):
        super().__init__(
            component_name="my_component",
            schema_manager=schema_manager,
            llm_client=llm_client
        )

    def get_input_schema_name(self) -> str:
        return "my_component_input_schema"

    def get_output_schema_name(self) -> str:
        return "my_component_output_schema"

    # That's all you need! The framework automatically:
    # - Loads system prompt from prompts/my_component/system.md
    # - Validates input against my_component_input_schema.json
    # - Formats input as JSON for user prompt
    # - Validates output against my_component_output_schema.json
    # - Handles retries with correction prompts
```

#### Advanced: Custom Correction Only

For advanced cases where you need custom correction logic:

```python
def apply_custom_correction(self, invalid_output, errors, schema):
    """Apply programmatic fixes before LLM-based correction."""
    # Try simple fixes first
    if any("confidence" in str(e) for e in errors):
        try:
            data = json.loads(invalid_output)
            data["confidence"] = 0.5  # Add default
            return json.dumps(data)
        except:
            pass
    return None  # Fall back to LLM-based correction
```

**Key Benefits**:
- **Less code**: No need to override `prepare_prompt()`, `_load_system_prompt()`, etc.
- **Consistency**: All components follow the same patterns
- **Maintainability**: Changes to conventions apply everywhere automatically
- **Focus on logic**: Spend time on domain logic, not boilerplate

### NoSQLEngine

Generic database interface for persistent storage of JSON data with support for collections, queries, and CRUD operations.

**Design Goals**:
- **Database Agnostic**: Abstract interface allows swapping backends (TinyDB, MongoDB, etc.)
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

**Query Operators** (TinyDB implementation):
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

2. **Create indexes** for frequently queried fields (when using production databases):
   ```python
   # TinyDB doesn't support indexes, but MongoDB does
   # Design queries with this in mind for migration
   ```

3. **Validate data** before inserting:
   ```python
   from agent_framework.core import SchemaManager

   schema_manager = SchemaManager("./schemas")
   is_valid, errors = schema_manager.validate(data, "model_schema")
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
    --model-cards-dir ./data/model_cards \
    --deployment-configs-dir ./data/deployment_configs \
    --registry-db ./data/model_registry.db \
    --llm-client openai \
    --api-key YOUR_API_KEY
```

**Directory Structure for Population**:
```
data/
├── model_cards/                     # Markdown model cards
│   ├── qwen-2.5-72b-q4.md
│   └── llama-3.1-70b.md
├── deployment_configs/              # JSON deployment configs
│   ├── qwen-2.5-72b-q4.json
│   └── llama-3.1-70b.json
└── model_registry.db                # TinyDB database (created automatically)
```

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
from agent_framework.core import SchemaManager, ModelRegistry
from agent_framework.components import ModelRecommender

# Initialize components
schema_manager = SchemaManager("./agent_framework/schemas")
registry = ModelRegistry(db_path="./data/model_registry.db")

# Get requirements from task decomposition
orchestration_requirements = {
    "model_requirements": {
        "required_capabilities": ["reasoning", "json_output"],
        "reasoning_depth": "advanced",
        "min_context_window": 16000
    },
    "execution_parameters": {
        "temperature": {"minimum": 0.0, "maximum": 0.8},
        "estimated_tokens": {"minimum": 500, "maximum": 2000}
    }
}

# Query registry for matching models
available_models = registry.query_models(
    orchestration_requirements["model_requirements"],
    top_n=5
)

# Use ModelRecommender to select optimal model
recommender = ModelRecommender(schema_manager, llm_client)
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
   curator = ModelMetadataCurator(schema_manager, llm_client)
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
curator = ModelMetadataCurator(schema_manager, llm_client)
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

The framework includes a complete set of agent-builder components that transform vague tasks into production-ready agent prompts. All components follow the same `BaseLLMComponent` pattern with automatic validation and retry logic.

### Available Components

#### 1. TaskDecomposer

**Purpose**: Analyzes complex tasks and determines whether decomposition into subtasks would improve execution.

**Input**: Task description and user context
**Output**: Decomposition analysis with execution plan and subtask specifications

```python
from agent_framework.components import TaskDecomposer

decomposer = TaskDecomposer(schema_manager, llm_client)
result = decomposer.execute({
    "task_description": "Analyze Q4 sales and create executive report",
    "user_context": "E-commerce company"
})
```

#### 2. DataContractDesigner

**Purpose**: Designs comprehensive data contracts and schemas for agent inputs/outputs.

**Input**: Task description and data requirements
**Output**: Complete data contract with input/output schemas and validation rules

```python
from agent_framework.components import DataContractDesigner

designer = DataContractDesigner(schema_manager, llm_client)
result = designer.execute({
    "task_description": "Process customer orders",
    "data_requirements": {
        "inputs": ["customer_id", "items", "payment_method"],
        "outputs": ["order_id", "confirmation"]
    }
})
```

#### 3. ModelMetadataCurator

**Purpose**: Enriches and curates metadata for AI models, ensuring standardized documentation.

**Input**: Model name, provider, and known capabilities
**Output**: Comprehensive model metadata with capabilities, limitations, and use cases

```python
from agent_framework.components import ModelMetadataCurator

curator = ModelMetadataCurator(schema_manager, llm_client)
result = curator.execute({
    "model_name": "gpt-4",
    "provider": "openai",
    "known_capabilities": ["text generation", "reasoning"]
})
```

#### 4. ModelRecommender

**Purpose**: Selects the optimal LLM model for task execution based on requirements.

**Input**: Subtask requirements and available models
**Output**: Model recommendation with configuration parameters

```python
from agent_framework.components import ModelRecommender

recommender = ModelRecommender(schema_manager, llm_client)
result = recommender.execute({
    "subtask_id": "task_1",
    "orchestration_requirements": {...},
    "available_models": [...]
})
```

#### 5. MethodRecommender

**Purpose**: Selects the optimal prompt engineering method for a given task.

**Input**: Subtask specification
**Output**: Method recommendation (RICE, CREATE, CoT, Few-Shot, RTF, Zero-Shot, or ReAct)

```python
from agent_framework.components import MethodRecommender

recommender = MethodRecommender(schema_manager, llm_client)
result = recommender.execute({
    "subtask_specification": {
        "description": "Extract key findings from research papers",
        "operation_type": "extraction"
    }
})
```

#### 6. Prompt Builders (7 Components)

**Purpose**: Generate production-ready prompts based on specific prompt engineering methods.

**Architecture**: Each prompt builder is now in its own file, all inheriting from `BasePromptBuilder`:
- `rice_prompt_builder.py`
- `create_prompt_builder.py`
- `chain_of_thought_prompt_builder.py`
- `few_shot_prompt_builder.py`
- `rtf_prompt_builder.py`
- `zero_shot_prompt_builder.py`
- `react_prompt_builder.py`

All prompt builders:
- Share the same input schema via `$ref` to `universal_prompt_builder_input_schema`
- Have individual input schema files (e.g., `rice_prompt_builder_input_schema.json`)
- Output method-specific structured prompts
- Follow the same convention-based approach

**Available Builders**:

1. **RicePromptBuilder** - RICE (Role, Instructions, Context, Examples)
   - Best for: Structured extraction, transformation, classification

2. **CreatePromptBuilder** - CREATE (Character, Request, Examples, Adjustments, Type, Extras)
   - Best for: Complex generation, analysis, comprehensive outputs

3. **ChainOfThoughtPromptBuilder**
   - Best for: Multi-step reasoning, logical deduction, transparent reasoning

4. **FewShotPromptBuilder**
   - Best for: Pattern matching, style replication, example-driven tasks

5. **RtfPromptBuilder** - RTF (Role, Task, Format)
   - Best for: Straightforward tasks with clear requirements

6. **ZeroShotPromptBuilder**
   - Best for: Simple, common, self-explanatory tasks

7. **ReactPromptBuilder** - ReAct (Reasoning + Acting)
   - Best for: Tool-using agents, iterative problem-solving

```python
from agent_framework.components import (
    RicePromptBuilder,
    CreatePromptBuilder,
    ChainOfThoughtPromptBuilder,
    FewShotPromptBuilder,
    RtfPromptBuilder,
    ZeroShotPromptBuilder,
    ReactPromptBuilder
)

# Example: Using RICE prompt builder
rice_builder = RicePromptBuilder(schema_manager, llm_client)
result = rice_builder.execute({
    "subtask_specification": {
        "description": "Extract customer sentiment from reviews",
        "operation_type": "extraction"
    },
    "method_recommendation": {
        "recommended_method": "rice"
    }
})
```

### Component Integration Example

Here's how to use multiple components together to build a complete agent workflow:

```python
from agent_framework.core import SchemaManager
from agent_framework.components import (
    TaskDecomposer,
    MethodRecommender,
    CreatePromptBuilder
)
from openai import OpenAI

# Setup
schema_manager = SchemaManager("./agent_framework/schemas")
llm_client = OpenAI(base_url="http://localhost:1234/v1", api_key="not-needed")

# Step 1: Decompose the task
decomposer = TaskDecomposer(schema_manager, llm_client)
decomposition = decomposer.execute({
    "task_description": "Analyze customer feedback and create report",
    "user_context": "E-commerce company"
})

# Step 2: For each subtask, recommend a method
method_recommender = MethodRecommender(schema_manager, llm_client)

for subtask in decomposition["execution_plan"]["subtasks"]:
    # Get method recommendation
    recommendation = method_recommender.execute({
        "subtask_specification": subtask
    })

    # Step 3: Build the prompt using recommended method
    if recommendation["recommended_method"] == "create":
        builder = CreatePromptBuilder(schema_manager, llm_client)
        prompt = builder.execute({
            "subtask_specification": subtask,
            "method_recommendation": recommendation
        })

        print(f"Generated {recommendation['recommended_method'].upper()} prompt")
        print(f"Confidence: {builder.get_execution_metadata()['confidence']}")
```

### Component Metadata

All components inherit automatic metadata tracking from `BaseLLMComponent`:

```python
component = TaskDecomposer(schema_manager, llm_client)
result = component.execute(input_data)
metadata = component.get_execution_metadata()

print(f"Component: {metadata['component']}")
print(f"Attempts: {metadata['attempts']}")
print(f"Confidence: {metadata['confidence']}")
print(f"Tokens used: {metadata['total_tokens']}")
print(f"Execution time: {metadata['execution_time_ms']}ms")

if metadata['requires_human_review']:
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
- SchemaManager automatically resolves all `$ref` pointers before validation

**Note**: SchemaManager automatically resolves all `$ref` pointers before sending to LLM.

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
- `error_handling_strategy`: retry, fallback, escalate, fail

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
- `execution_config`: Temperature, max_tokens, stop_sequences
- `validation_rule`: Runtime validation rules
- `error_handling_config`: Strategy + max retries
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

Provide context with variable substitution:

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
# Run all tests
pytest

# Run with coverage
pytest --cov=agent_framework --cov-report=html

# Run specific test file
pytest agent_framework/tests/test_schema_manager.py

# Run with verbose output
pytest -v
```

### Writing Tests for Components

```python
import pytest
from unittest.mock import Mock
from agent_framework.core import SchemaManager
from agent_framework.components import YourComponent

@pytest.fixture
def schema_manager():
    return SchemaManager("./agent_framework/schemas")

@pytest.fixture
def mock_llm_client():
    client = Mock()
    # Configure mock responses
    response = Mock()
    response.choices[0].message.content = '{"result": "test"}'
    client.chat.completions.create.return_value = response
    return client

def test_component_execution(schema_manager, mock_llm_client):
    component = YourComponent(schema_manager, mock_llm_client)
    result = component.execute({"input": "test"})
    assert result["result"] == "test"
```

## Agent Workflow Execution

The enhanced BaseLLMComponent enables powerful agent workflow execution by chaining multiple component instances with different data contracts and prompts:

### Workflow Chaining Example

```python
from agent_framework.core import BaseLLMComponent, SchemaManager
from openai import OpenAI

# Setup
llm_client = OpenAI(base_url="http://localhost:1234/v1", api_key="not-needed")

# Step 1: Extract entities from text
extractor = BaseLLMComponent(
    component_name="entity_extractor",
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
classifier = BaseLLMComponent(
    component_name="entity_classifier",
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
summarizer = BaseLLMComponent(
    component_name="summarizer",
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
print(f"Extraction confidence: {extractor.get_execution_metadata()['confidence']}")
print(f"Classification confidence: {classifier.get_execution_metadata()['confidence']}")
print(f"Summary confidence: {summarizer.get_execution_metadata()['confidence']}")
```

### Benefits for Agent Workflows

1. **No File Dependencies**: Define schemas and prompts inline for dynamic workflows
2. **Reusable Components**: Create component instances on-the-fly with different configurations
3. **Type Safety**: Each workflow step is validated against its data contract
4. **Automatic Retries**: Failed validations trigger correction prompts automatically
5. **Confidence Tracking**: Monitor quality at each workflow step
6. **Standard Implementation**: All components use the same execution pipeline

### Dynamic Workflow Generation

You can even generate workflows dynamically from task decomposition:

```python
# Get subtasks from TaskDecomposer
decomposition = task_decomposer.execute({
    "task_description": "Analyze customer feedback and create report"
})

# For each subtask, create a component instance
for subtask in decomposition["execution_plan"]["subtasks"]:
    # Create component with subtask's data contract
    component = BaseLLMComponent(
        component_name=subtask["task_id"],
        llm_client=llm_client,
        input_schema=subtask["data_contract"]["input_schema"],
        output_schema=subtask["data_contract"]["output_schema"],
        system_prompt=subtask["generated_prompt"]["system_prompt"]
    )

    # Execute with data from previous step
    result = component.execute(input_data)

    # Pass result to next step
    input_data = result
```

## Advanced Usage

### Custom Retry Logic

Override `_correct_invalid_output()` for custom correction strategies:

```python
def _correct_invalid_output(
    self,
    invalid_output: str,
    validation_errors: List[str],
    schema: Dict[str, Any]
) -> str:
    # Custom correction logic
    # Return corrected LLM response
    pass
```

### Custom Response Parsing

Override `_parse_llm_response()` for non-JSON formats:

```python
def _parse_llm_response(self, response: str) -> Dict[str, Any]:
    # Parse custom format (YAML, XML, etc.)
    # Return as dictionary
    pass
```

### Streaming Responses

Modify `_call_llm()` to support streaming:

```python
def _call_llm(self, system_prompt: str, user_prompt: str) -> str:
    stream = self.llm_client.chat.completions.create(
        messages=[...],
        stream=True
    )

    full_response = ""
    for chunk in stream:
        delta = chunk.choices[0].delta.content
        if delta:
            full_response += delta
            # Optional: callback for streaming UI

    return full_response
```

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

For 20k context window optimization:

```python
component = TaskDecomposer(
    schema_manager=schema_manager,
    llm_client=llm_client,
    llm_temperature=0.7,      # Balanced creativity
    llm_max_tokens=4096       # Limit response length
)
```

## Troubleshooting

### Schema Validation Errors

**Problem**: `RefResolutionError` when loading schema

**Solution**: Ensure `$ref` paths are relative to schema directory:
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
schema_manager = SchemaManager("./agent_framework/schemas")
schema_manager.preload_schemas([
    "task_decomposer_input",
    "task_decomposer_output",
    "task_clarifier_output"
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

Components are stateless and thread-safe:

```python
from concurrent.futures import ThreadPoolExecutor

def process_task(task_data):
    decomposer = TaskDecomposer(schema_manager, llm_client)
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

1. Create input/output schemas in `schemas/`
2. Create system prompt in `prompts/component_name/`
3. Implement component extending `BaseLLMComponent`
4. Write tests in `tests/test_component_name.py`
5. Update `components/__init__.py` to export component

### Code Quality Standards

- Follow PEP 8 style guidelines
- Use type hints throughout
- Write comprehensive docstrings (Google style)
- Maintain >80% test coverage
- Document design decisions in code comments

## License

[Your License Here]

## Support

For issues, questions, or contributions, please [file an issue](link-to-issues) or contact the development team.
