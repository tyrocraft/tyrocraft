# LLM Components Guide

Guide to `AgentComponent` and `PrebuiltAgentComponent`, the classes that make validated LLM calls, and to the bundled components built on them.

## Overview

- **`AgentComponent`**: runtime-configurable. Schemas, system prompt and LLM parameters are passed in directly; no files are needed. The `WorkflowEngine` creates one for every task node.
- **`PrebuiltAgentComponent`**: an `AgentComponent` that loads the schemas and prompts of a bundled component (`task_decomposer`, `rice_prompt_builder`, ...) by name.

Both provide:
- Multi-step validation of inputs and outputs
- Progressive retry strategy with escalating schema guidance
- Derived field validation
- Execution metadata tracking
- Error handling with typed exceptions

Both are exported from `agent_framework.core`.

## AgentComponent

### Features

- Dynamic configuration (no file loading)
- Multi-step validation pipeline
- Progressive retry with schema guidance (simple → enhanced → full → correction)
- Strict response structure (`response_format` with the output schema)
- Derived field validation using `SchemaComparator`
- Optional tool calls: with a toolbox (the engine sets one for nodes with [MCP tools](../../README.md#mcp-tools)), the model may call tools before it answers

### Usage

```python
from openai import OpenAI
from agent_framework.core import AgentComponent

client = OpenAI(base_url="http://localhost:8000/v1", api_key="not-needed")

component = AgentComponent(
    input_schema={
        "type": "object",
        "required": ["task"],
        "properties": {
            "task": {"type": "string", "minLength": 1}
        }
    },
    output_schema={
        "type": "object",
        "required": ["result", "confidence"],
        "properties": {
            "result": {"type": "string"},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1}
        }
    },
    system_prompt="You are a helpful assistant.",
    llm_client=client,
    llm_parameters={"model": "my-served-model", "temperature": 0.7, "max_tokens": 1000},
    max_retries=4,
    custom_correction_prompt="Please fix the validation errors."
)

# Execute
result = component.execute({"task": "Analyze this"})
print(result)  # {"result": "...", "confidence": 0.95}
# In async code: result = await component.execute_async({...}) awaits the
# requests (and tool calls); cancelling the task cancels the request in flight.

# Check metadata (an ExecutionMetadata dataclass)
metadata = component.get_execution_metadata()
print(f"Attempts: {metadata.attempts}")
print(f"Confidence: {metadata.confidence}")
```

**Parameters:**

| Parameter | Description |
|-----------|-------------|
| `input_schema`, `output_schema` | JSON Schemas (dicts); both are checked to be valid schemas |
| `system_prompt` | System prompt text |
| `llm_client` | Any client with an OpenAI SDK-compatible `chat.completions.create` (`openai.OpenAI`, `openai.AzureOpenAI`, wrappers); other objects raise `TypeError` |
| `llm_parameters` | Sent with every request: `model` (required, no default), `temperature`, `max_tokens`, ... |
| `max_retries` | Total attempts, including the first (default 4) |
| `custom_correction_prompt` | Extra guidance added to correction prompts (4th attempt on) |

Set `llm_parameters["model"]` to the name your server serves; without it the call raises `LLMError` before any request is sent. In workflows the engine sets it per node (see `WorkflowEngine(default_model=...)`).

### Validation Pipeline

1. **Schema check**: the input and output schemas must be valid JSON Schemas
2. **Input data validation**: input is validated against the input schema (fails fast with `InputValidationError`)
3. **LLM execution**: the instruction (system prompt, input data, schema guidance) is sent with a strict response format
4. **Output validation**:
   - Schema validation
   - Required fields check
   - Derived fields validation (fields not taken from the input)

### Retry Strategy

- **1st attempt**: Simple schema guide (constraints only)
- **2nd attempt**: Enhanced schema guide (+ types, mandatory/optional)
- **3rd attempt**: Full schema guide (+ paths, descriptions)
- **4th+ attempts**: Correction prompt with the previous answer and its errors, plus `custom_correction_prompt`

`max_retries` is the total number of attempts. If none is valid, `OutputValidationError` is raised.

## PrebuiltAgentComponent

### Features

- Inherits all `AgentComponent` functionality
- Loads the schemas and prompts of a bundled component by name
- Resolves `$ref` in schemas (through `SchemaLoader`)

### Files

```
agent_framework/
├── schemas/
│   ├── {component_name}_input_schema.json
│   └── {component_name}_output_schema.json
└── prompts/
    └── {component_name}/
        ├── system.md
        └── correction.md  (optional, used as custom_correction_prompt)
```

### Usage

```python
from openai import OpenAI
from agent_framework.core import PrebuiltAgentComponent

client = OpenAI(base_url="http://localhost:8000/v1", api_key="not-needed")

# Loads:
# - schemas/task_decomposer_input_schema.json
# - schemas/task_decomposer_output_schema.json
# - prompts/task_decomposer/system.md
# - prompts/task_decomposer/correction.md (if it exists)
component = PrebuiltAgentComponent(
    component_name="task_decomposer",
    llm_client=client,
    llm_parameters={"model": "my-served-model", "temperature": 0.7},
)

result = component.execute({"task_description": "Analyze Q4 sales data"})
```

Signature: `PrebuiltAgentComponent(component_name, llm_client, schema_loader=None, prompt_loader=None, llm_parameters=None, max_retries=3)`. Pass a `SchemaLoader`/`PromptLoader` to read the files from other directories.

With the default loaders, `component_name` must be the name of a bundled component (see [Available Prebuilt Components](#available-prebuilt-components)); any other name raises `AssertionError`. When you pass both a `SchemaLoader` and a `PromptLoader`, any name is accepted, e.g. `PrebuiltAgentComponent("my_component", llm_client, schema_loader=SchemaLoader("./my_schemas"), prompt_loader=PromptLoader("./my_prompts"), llm_parameters={"model": "..."})`. See also [Example 2](#example-2-data-extractor-with-file-based-schemas).

## Examples

### Example 1: Code Reviewer

```python
from openai import OpenAI
from agent_framework.core import AgentComponent

client = OpenAI()

code_reviewer = AgentComponent(
    input_schema={
        "type": "object",
        "required": ["code", "language"],
        "properties": {
            "code": {"type": "string", "minLength": 1},
            "language": {"type": "string", "enum": ["python", "javascript", "java"]}
        }
    },
    output_schema={
        "type": "object",
        "required": ["analysis", "issues", "suggestions", "rating"],
        "properties": {
            "analysis": {"type": "string", "minLength": 10},
            "issues": {
                "type": "array",
                "items": {"type": "string"}
            },
            "suggestions": {
                "type": "array",
                "items": {"type": "string"}
            },
            "rating": {"type": "integer", "minimum": 1, "maximum": 10}
        }
    },
    system_prompt="You are an expert code reviewer. Analyze code for bugs, style, and improvements.",
    llm_client=client,
    llm_parameters={"model": "gpt-4", "temperature": 0.3}
)

result = code_reviewer.execute({
    "code": "def calculate(x, y): return x + y",
    "language": "python"
})

print(f"Rating: {result['rating']}/10")
print(f"Issues: {result['issues']}")
print(f"Suggestions: {result['suggestions']}")
```

### Example 2: Data Extractor with File-Based Schemas

Keep your own schemas and prompts in files and load them with `SchemaLoader` and `PromptLoader`.

**my_schemas/data_extractor_input_schema.json:**
```json
{
  "$schema": "http://json-schema.org/draft-07/schema#",
  "type": "object",
  "required": ["text"],
  "properties": {
    "text": {
      "type": "string",
      "minLength": 1,
      "description": "Text to extract data from"
    }
  }
}
```

**my_schemas/data_extractor_output_schema.json:**
```json
{
  "$schema": "http://json-schema.org/draft-07/schema#",
  "type": "object",
  "required": ["entities", "sentiment"],
  "properties": {
    "entities": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["name", "type"],
        "properties": {
          "name": {"type": "string"},
          "type": {"type": "string", "enum": ["person", "organization", "location"]}
        }
      }
    },
    "sentiment": {
      "type": "string",
      "enum": ["positive", "negative", "neutral"]
    }
  }
}
```

**my_prompts/data_extractor/system.md:**
```
You are a data extraction assistant. Extract entities and determine sentiment from text.
```

**Python code:**

```python
from openai import OpenAI
from agent_framework.core import AgentComponent, PromptLoader, SchemaLoader

client = OpenAI()
schemas = SchemaLoader("./my_schemas")
prompts = PromptLoader("./my_prompts")

extractor = AgentComponent(
    input_schema=schemas.get_resolved_schema("data_extractor_input_schema"),
    output_schema=schemas.get_resolved_schema("data_extractor_output_schema"),
    system_prompt=prompts.load_prompt("data_extractor", "system"),
    llm_client=client,
    llm_parameters={"model": "gpt-4"},
)

result = extractor.execute({
    "text": "Apple Inc. announced a new product at their Cupertino headquarters."
})

print(result)
# {
#   "entities": [
#     {"name": "Apple Inc.", "type": "organization"},
#     {"name": "Cupertino", "type": "location"}
#   ],
#   "sentiment": "neutral"
# }
```

In a workflow, the same files are referenced from a task node (`"source_type": "file"`), with the engine's loaders pointing at your directories (see the [README](../../README.md#quick-start)).

## Error Handling

### Input Validation Errors

```python
from agent_framework.core import InputValidationError

try:
    result = component.execute({"invalid": "data"})
except InputValidationError as e:
    print("Input validation failed:")
    for error in e.errors:
        print(f"  - {error}")
```

### Output Validation Errors

```python
from agent_framework.core import OutputValidationError

try:
    result = component.execute(data)
except OutputValidationError as e:
    print(f"Output validation failed after {e.attempts} attempts:")
    for error in e.errors:
        print(f"  - {error}")
    print(f"Invalid output: {e.output_data}")
    print(f"Errors of every attempt: {e.all_errors}")
```

### LLM Errors

```python
from agent_framework.core import LLMError

try:
    result = component.execute(data)
except LLMError as e:
    print(f"LLM call failed: {e}")
    print(f"Original error: {e.original_error}")
```

## Execution Metadata

```python
result = component.execute(data)
metadata = component.get_execution_metadata()

print(f"Attempts: {metadata.attempts}")                     # Number of attempts
print(f"Confidence: {metadata.confidence}")                 # 1.0 - (attempts-1)*0.2
print(f"Input valid: {metadata.input_valid}")               # Was input valid?
print(f"Output valid: {metadata.output_valid}")             # Was output valid?
print(f"Requires review: {metadata.requires_human_review}") # Confidence < 0.7
print(f"Total tokens: {metadata.total_tokens}")             # Token usage (if reported)
print(f"Execution time: {metadata.execution_time_ms}ms")    # Execution time
print(f"Tool calls: {metadata.tool_calls}")                 # MCP tool calls made
print(f"Validation errors: {metadata.validation_errors}")   # All errors
```

## Best Practices

### 1. Schema Design

- Use specific types and constraints
- Add descriptions for clarity
- Mark fields as required when necessary
- Use enums for limited value sets

### 2. System Prompts

- Be clear and specific about the task
- Include output format expectations
- Provide examples if helpful
- Keep prompts concise

### 3. Retry Configuration

- Set `max_retries` (total attempts) based on task complexity
- Use `custom_correction_prompt` for specific guidance
- Check the execution metadata for attempts and confidence

### 4. Error Handling

- Always handle `InputValidationError` (input issues)
- Catch `OutputValidationError` for LLM response issues
- Handle `LLMError` for API failures

## Testing

```bash
pytest agent_framework/tests/test_agent_component.py
pytest agent_framework/tests/test_prebuilt_agent_component.py
```

## Available Prebuilt Components

Each bundled component is a `PrebuiltAgentComponent` subclass in `agent_framework.components`, constructed as `Component(llm_client, schema_loader=None, prompt_loader=None, max_retries=3, llm_parameters=None)`. Choose the model with `llm_parameters`, for example `TaskDecomposer(llm_client, llm_parameters={"model": "my-served-model"})`; without a `"model"` the call raises `LLMError`. This is the same as `PrebuiltAgentComponent("<component_name>", llm_client, llm_parameters=...)`.

| Component | `component_name` | Purpose |
|-----------|------------------|---------|
| `TaskClarifier` | `task_clarifier` | Clarifies vague user requests into well-specified task definitions (interactive: `execute_conversation()` in a terminal, or the studio's prebuilt *Build a workflow*) |
| `TaskDecomposer` | `task_decomposer` | Decomposes complex tasks into subtasks with dependency analysis |
| `DataContractDesigner` | `data_contract_designer` | Designs input/output contracts and enriches each subtask with its workflow context |
| `MethodRecommender` | `method_recommender` | Recommends the prompt engineering method for a subtask |
| `ToolSelector` | `tool_selector` | Chooses a subtask's MCP tools from the available tools |
| `RicePromptBuilder` | `rice_prompt_builder` | Builds prompts using the RICE framework |
| `CreatePromptBuilder` | `create_prompt_builder` | Builds prompts using the CREATE framework |
| `ChainOfThoughtPromptBuilder` | `chain_of_thought_prompt_builder` | Builds chain-of-thought reasoning prompts |
| `FewShotPromptBuilder` | `few_shot_prompt_builder` | Builds few-shot learning prompts |
| `RtfPromptBuilder` | `rtf_prompt_builder` | Builds prompts using the RTF framework |
| `ZeroShotPromptBuilder` | `zero_shot_prompt_builder` | Builds zero-shot direct prompts |
| `ReactPromptBuilder` | `react_prompt_builder` | Builds ReAct (Reasoning + Acting) prompts |
| `ModelRecommender` | `model_recommender` | Recommends a model (from the available ones) and its parameters |
| `ModelMetadataCurator` | `model_metadata_curator` | Curates model metadata from model cards for the model registry |
| `WorkflowAssembler` | `workflow_assembler` | Assembles a workflow definition from pipeline outputs with an LLM (standalone; not used by `build()`, validate its output with `engine.validate()`) |

The input each component expects is listed in the [Infrastructure Guide](../../docs/INFRASTRUCTURE_GUIDE.md#integrated-agent-builder-components).

### Workflow Builder Pipeline

`WorkflowEngine.build()` runs the components as a meta-workflow:

```
task clarifier output → TaskDecomposer → DataContractDesigner →
[Loop over subtasks: MethodRecommender → ToolSelector (only with MCP servers) →
 PromptBuilder (switch on the method) → ModelRecommender] →
assembly in Python (core/workflow_assembly.py) → validated workflow_definition
```

See [Using the Workflow Builder](../../README.md#using-the-workflow-builder).

### WorkflowAssembler

`build()` is the supported way to create a workflow: it assembles the definition deterministically in Python and does not call the LLM-based `WorkflowAssembler`. Use `WorkflowAssembler` only as a standalone component, for experimenting with LLM assembly or in a custom builder (`examples/workflows/workflow_builder_template.json` shows such a layout). Its output schema mirrors `workflow_definition_schema.json`, but an LLM can still produce a definition that is semantically invalid (unknown node references, broken data flow), so always check it with `engine.validate()` before running it:

```python
from agent_framework.components import WorkflowAssembler

assembler = WorkflowAssembler(llm_client=client, llm_parameters={"model": "my-served-model"})

result = assembler.execute({
    "workflow_context": {...},      # see workflow_assembler_input_schema.json
    "subtask_packages": [...],
})

workflow_definition = result["workflow_definition"]
is_valid, errors = engine.validate(workflow_definition)
```
