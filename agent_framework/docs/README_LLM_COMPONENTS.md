# LLM Components Guide

Comprehensive guide for the new LLMComponent and PrebuiltLLMComponent classes.

## Overview

The library provides two new LLM component classes for building validated LLM-powered applications:

- **LLMComponent**: Runtime-configurable component with dynamic schemas and prompts
- **PrebuiltLLMComponent**: File-based component that loads schemas and prompts from directories

Both classes provide:
- Multi-step validation of inputs and outputs
- Progressive retry strategy with escalating schema guidance
- Derived field validation
- Execution metadata tracking
- Comprehensive error handling

## LLMComponent

### Features

- Dynamic configuration (no file loading)
- Multi-step validation pipeline
- Progressive retry with schema guidance (simple → enhanced → full → correction)
- Strict response structure enforcement
- Derived field validation using SchemaComparator

### Usage

```python
from agent_framework.core import AgentComponent
import openai

client = openai.OpenAI(api_key="your-key")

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
    llm_parameters={"temperature": 0.7, "max_tokens": 1000},
    max_retries=3,
    custom_correction_prompt="Please fix the validation errors."
)

# Execute
result = component.execute({"task": "Analyze this"})
print(result)  # {"result": "...", "confidence": 0.95}

# Check metadata
metadata = component.get_execution_metadata()
print(f"Attempts: {metadata['attempts']}")
print(f"Confidence: {metadata['confidence']}")
```

### Validation Pipeline

1. **Input Schema Validation**: Validates that schemas are valid JSON schemas
2. **Input Data Validation**: Validates input data against input schema
3. **LLM Execution**: Sends to LLM with schema guidance and strict response format
4. **Output Validation**:
   - Schema validation
   - Required fields check
   - Derived fields validation (checks fields not in input)

### Retry Strategy

- **1st attempt**: Simple schema guide (constraints only)
- **2nd attempt**: Enhanced schema guide (+ types, mandatory/optional)
- **3rd attempt**: Full schema guide (+ paths, descriptions)
- **4th+ attempts**: Full guide + custom correction prompt

## PrebuiltLLMComponent

### Features

- Inherits all LLMComponent functionality
- Auto-loads schemas and prompts from files
- Convention-based file organization
- Supports schema $ref resolution

### File Structure

```
project/
├── schemas/
│   ├── {component_name}_input.json
│   └── {component_name}_output.json
└── prompts/
    └── {component_name}/
        ├── system.md
        └── correction.md  (optional)
```

### Usage

```python
from agent_framework.core import PrebuiltAgentComponent
import openai

client = openai.OpenAI(api_key="your-key")

# Auto-loads from:
# - schemas/task_analyzer_input.json
# - schemas/task_analyzer_output.json
# - prompts/task_analyzer/system.md
# - prompts/task_analyzer/correction.md (if exists)
component = PrebuiltAgentComponent(
    component_name="task_analyzer",
    llm_client=client,
    schema_directory="./schemas",
    prompt_directory="./prompts",
    llm_parameters={"temperature": 0.7}
)

result = component.execute({"task": "Analyze data"})
```

## Examples

### Example 1: Code Reviewer

```python
from agent_framework.core import AgentComponent
import openai

client = openai.OpenAI()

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

### Example 2: Data Extractor with Prebuilt Config

Create files:

**schemas/data_extractor_input.json:**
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

**schemas/data_extractor_output.json:**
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

**prompts/data_extractor/system.md:**
```
You are a data extraction assistant. Extract entities and determine sentiment from text.
```

**Python code:**

```python
from agent_framework.core import PrebuiltAgentComponent
import openai

client = openai.OpenAI()

extractor = PrebuiltAgentComponent(
    component_name="data_extractor",
    llm_client=client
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

## Error Handling

### Input Validation Errors

```python
from agent_framework.core import InputValidationError

try:
    result = component.execute({"invalid": "data"})
except InputValidationError as e:
    print(f"Input validation failed:")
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

print(f"Attempts: {metadata['attempts']}")                  # Number of retry attempts
print(f"Confidence: {metadata['confidence']}")              # 1.0 - (attempts-1)*0.2
print(f"Input valid: {metadata['input_valid']}")            # Was input valid?
print(f"Output valid: {metadata['output_valid']}")          # Was output valid?
print(f"Requires review: {metadata['requires_human_review']}")  # Confidence < 0.7
print(f"Total tokens: {metadata['total_tokens']}")          # Token usage
print(f"Execution time: {metadata['execution_time_ms']}ms") # Execution time
print(f"Validation errors: {metadata['validation_errors']}")    # All errors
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

- Set `max_retries` based on task complexity
- Use `custom_correction_prompt` for specific guidance
- Monitor `execution_metadata` for insights

### 4. Error Handling

- Always handle `InputValidationError` (input issues)
- Catch `OutputValidationError` for LLM response issues
- Handle `LLMError` for API failures

## Testing

The components come with comprehensive unit tests achieving 98% code coverage:

```bash
pytest agent_framework/tests/test_agent_component.py -v --cov
pytest agent_framework/tests/test_prebuilt_agent_component.py -v --cov
```

## Differences from BaseLLMComponent

| Feature | LLMComponent | PrebuiltLLMComponent | BaseLLMComponent |
|---------|-------------|---------------------|------------------|
| Configuration | Runtime | File-based | File-based |
| Schema loading | Parameters | Auto-load | Auto-load |
| Prompt loading | Parameter | Auto-load | Auto-load |
| Schema guidance | Progressive (3 levels) | Progressive (3 levels) | Basic |
| Derived field validation | ✓ | ✓ | ✗ |
| Strict response format | ✓ | ✓ | ✗ |
| Correction prompt | Custom + fallback | Custom + fallback | Basic |
| Use case | Dynamic/runtime | Convention-based | Legacy |

## Migration from BaseLLMComponent

### Before (BaseLLMComponent):
```python
from agent_framework.core import BaseLLMComponent

class MyComponent(BaseLLMComponent):
    def get_input_schema_name(self):
        return "my_component_input_schema"
    
    def get_output_schema_name(self):
        return "my_component_output_schema"

component = MyComponent(
    component_name="my_component",
    llm_client=client,
    schema_manager=schema_manager
)
```

### After (PrebuiltLLMComponent):

```python
from agent_framework.core import PrebuiltAgentComponent

component = PrebuiltAgentComponent(
    component_name="my_component",
    llm_client=client,
    schema_directory="./schemas",
    prompt_directory="./prompts"
)
```

Rename your files:
- `my_component_input_schema.json` → `my_component_input.json`
- `my_component_output_schema.json` → `my_component_output.json`

## Available Prebuilt Components

The framework includes the following prebuilt components:

| Component | Purpose |
|-----------|---------|
| `TaskClarifier` | Clarifies vague user requests into well-specified task definitions |
| `TaskDecomposer` | Decomposes complex tasks into subtasks with dependency analysis |
| `DataContractDesigner` | Designs input/output schemas and data flow contracts |
| `MethodRecommender` | Recommends optimal prompt engineering method |
| `RicePromptBuilder` | Builds prompts using RICE framework |
| `CreatePromptBuilder` | Builds prompts using CREATE framework |
| `ChainOfThoughtPromptBuilder` | Builds chain-of-thought reasoning prompts |
| `FewShotPromptBuilder` | Builds few-shot learning prompts |
| `RtfPromptBuilder` | Builds prompts using RTF framework |
| `ZeroShotPromptBuilder` | Builds zero-shot direct prompts |
| `ReactPromptBuilder` | Builds ReAct (Reasoning + Acting) prompts |
| `ModelRecommender` | Recommends optimal LLM model and parameters |
| `ModelMetadataCurator` | Curates model metadata from model cards |
| `WorkflowAssembler` | Assembles complete workflow definitions from pipeline outputs |

### Workflow Builder Pipeline

The components can be orchestrated in a workflow builder pipeline:

```
workflow_input → TaskClarifier → TaskDecomposer → DataContractDesigner →
[Loop over subtasks: MethodRecommender → PromptBuilder (switch) → ModelRecommender] →
WorkflowAssembler → workflow_definition
```

### Using WorkflowAssembler

The `WorkflowAssembler` is the final component in the workflow builder pipeline:

```python
from agent_framework.components import WorkflowAssembler

assembler = WorkflowAssembler(llm_client=client)

result = assembler.execute({
    "workflow_context": {
        "workflow_id": "my_workflow",
        "task_decomposer_output": {...},
        "data_contract_designer_output": {...}
    },
    "subtask_packages": [
        {
            "subtask_id": "subtask_1",
            "method_recommendation": {...},
            "prompt_builder_output": {...},
            "model_recommendation": {...}
        }
    ],
    "assembly_options": {
        "workflow_name": "My Generated Workflow",
        "version": "1.0.0"
    }
})

# Access the complete workflow definition
workflow_definition = result["workflow_definition"]
assembly_report = result["assembly_report"]
print(f"Nodes created: {assembly_report['nodes_created']}")
print(f"Confidence: {result['metadata']['confidence']}")
```
