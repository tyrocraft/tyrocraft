# LLM Components Guide

Guide to `AgentComponent` and `PrebuiltAgentComponent`, the classes that make validated LLM calls, to the `PromptLoader` they read prompts with, and to the bundled components built on them.

## Overview

- **`AgentComponent`**: runtime-configurable. Schemas, system prompt and LLM parameters are passed in directly; no files are needed. The `WorkflowEngine` creates one for every task node.
- **`PrebuiltAgentComponent`**: an `AgentComponent` that loads the schemas and prompts of a bundled component (`task_decomposer`, `rice_prompt_builder`, ...) by name.

Both provide:
- Multi-step validation of inputs and outputs
- Progressive retry strategy with escalating schema guidance
- Derived field validation
- Execution metadata tracking
- Error handling with typed exceptions

Both are imported from `agent_framework.core` ([public API](../../docs/guide/public-api.md)).

## AgentComponent

### Features

- Dynamic configuration (no file loading)
- Multi-step validation pipeline
- Progressive retry with schema guidance (simple → enhanced → full → correction)
- Strict response structure (`response_format` with the output schema)
- Derived field validation using `SchemaComparator`
- Optional tool calls: with a toolbox (the engine sets one for nodes with [MCP tools](../../docs/guide/mcp.md#mcp-tools)), the model may call tools before it answers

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
| `llm_client` | Any client with an OpenAI SDK-compatible `chat.completions.create` (the `ChatCompletionsClient` protocol: `openai.OpenAI`, `openai.AzureOpenAI`, or a wrapper adding retries, caching or tracing, which must forward the `timeout=` argument); other objects raise `TypeError`. For a server without an OpenAI-compatible API, put an OpenAI-compatible proxy in front of it |
| `llm_parameters` | Sent with every request: `model` (required, no default), `temperature`, `max_tokens`, ... |
| `max_retries` | Total attempts, including the first (default 4) |
| `custom_correction_prompt` | Replaces the default instruction of correction prompts (4th attempt on), which still carry the system prompt, the full schema guidance, the previous answer and its errors |

Set `llm_parameters["model"]` to the name your server serves; without it the call raises `LLMError` before any request is sent. In workflows the engine sets it per node (see `WorkflowEngine(default_model=...)`).

### Validation Pipeline

1. **Schema check**: the input and output schemas must be valid JSON Schemas
2. **Input data validation**: input is validated against the input schema (fails fast with `InputValidationError`)
3. **LLM execution**: the instruction (system prompt, input data, schema guidance) is sent with a strict response format. If the server rejects that format (HTTP 400, e.g. a schema keyword such as `uniqueItems` its output grammar cannot enforce), the request is sent again without it, as are the component's later requests; step 4 still validates against the full schema
4. **Output validation**:
   - Schema validation
   - Required fields check
   - Derived fields validation (fields not taken from the input)

### Retry Strategy

- **1st attempt**: Simple schema guide (constraints only)
- **2nd attempt**: Enhanced schema guide (+ types, mandatory/optional) and the errors of the previous answer
- **3rd attempt**: Full schema guide (+ paths, descriptions) and the errors of the previous answer
- **4th+ attempts**: Correction prompt with the full schema guidance, the previous answer and its errors; `custom_correction_prompt`, if set, replaces its default instruction

`max_retries` is the total number of attempts. If none is valid, `OutputValidationError` is raised.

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

### Concurrency

Components keep no state between executions except the metadata of the last one, so create one instance per thread (or per call) to keep that metadata separate:

```python
from concurrent.futures import ThreadPoolExecutor

def process_task(task_data):
    decomposer = PrebuiltAgentComponent("task_decomposer", llm_client, llm_parameters=params)
    return decomposer.execute(task_data)

with ThreadPoolExecutor(max_workers=4) as executor:
    results = executor.map(process_task, task_list)
```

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

## PromptLoader

`PromptLoader` loads prompt files and renders templates. It provides instance-based prompt management with thread-safe caching and automatic file discovery, following the same design principles as SchemaLoader.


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
│   ├── correction.md      # Optional: the correction instruction (custom_correction_prompt)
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

**Template syntax** (`render_prompt`): required variables `{variable_name}`, optional ones with a default `{variable_name:default_value}`; formatting (whitespace, newlines) is preserved. Components send the system prompt, the input data and the schema guidance and use no user templates; render your own templates for your own calls:

```markdown
Task Description:
{task_description}

Context:
{user_context:No additional context provided}
```

Loaded prompts are cached; after editing prompt files in a long-running process, call `loader.clear_cache()`. A missing prompt raises `FileNotFoundError`: the file must be `prompts/<component>/<type>.md` (or `.txt`), e.g. `system.md`, not `System.md`.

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

### Example 3: Chaining Components by Hand

`AgentComponent` instances with different data contracts and prompts can be chained by hand. For dependencies, branching, parallelism, error handling and run history, define a workflow and run it with the `WorkflowEngine` instead (see [Running Workflows](../../docs/guide/running-workflows.md)). Pass `llm_parameters={"model": ...}` to each component to choose the model; the example leaves it out for brevity.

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

Describe the behavior and let the output schema define the format: the component adds the schema guidance itself. See the [Prompt Design Guide](../../docs/PROMPT_DESIGN_GUIDE.md).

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
| `TaskClarifier` | `task_clarifier` | Clarifies vague user requests into well-specified task definitions (interactive: `execute_conversation()` in a terminal, or the studio's prebuilt *Clarify a task*) |
| `WorkflowRecommender` | `workflow_recommender` | Finds the [existing workflows](../../docs/guide/building-workflows.md#existing-workflows-as-steps) that do a part of a task |
| `TaskDecomposer` | `task_decomposer` | Decomposes complex tasks into subtasks with dependency analysis |
| `DataContractDesigner` | `data_contract_designer` | Designs each subtask's input/output contracts and orchestration hints |
| `MethodRecommender` | `method_recommender` | Recommends the prompt engineering method for a subtask |
| `ToolAssigner` | `tool_assigner` | Finds the tool that does each step of a given plan, for a workflow [without a model](../../docs/guide/building-workflows.md#without-a-model) |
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

### Inputs and outputs

Each component's input is the output of the previous builder step, so the easiest way to run them together is `engine.build()`. To call one directly, pass input that matches its input schema (`agent_framework/schemas/{name}_input_schema.json`):

| Component (`agent_framework.components`) | Required input | Produces |
|---|---|---|
| `TaskClarifier` | `user` (the request, then each reply), `clarification_history` (the previous turn's); optional `process` (fixed steps and the questions they leave open), `without_model` and `available_tools`; run interactively with `execute_conversation()` | `task_specification` (its `clarification_history`'s last entry, with an empty `answer`, is the next question or the proposal), `readiness_assessment`, `metadata` |
| `WorkflowRecommender` | `task_description` (as for the decomposer), `available_workflows` (name, description and fields of each) | `recommendations` (`workflow`, `reason`), possibly none |
| `TaskDecomposer` | `task_description` (optional `available_tools`, `available_workflows` (the recommended ones, with their schemas), `without_model`, `user_context`) | `decomposition_analysis`, `execution_plan` (subtasks, optional control flow), `dependency_graph`, `metadata` |
| `DataContractDesigner` | `execution_plan` (from the decomposer), `task_context` (`task_name`, `task_description`, `clarification_history`) (optional `available_tools`, `available_workflows`; `batch` and `earlier_contracts` for [large plans](../../docs/guide/building-workflows.md#large-plans); `previous_answer` and `problems` to correct an answer) | `workflow_id`, `enriched_subtasks`, `validation_report`, for control flow also `control_flow` |
| `MethodRecommender` | `subtask_specification`: an enriched subtask from the designer, completed by `join_contracts` ([example](#running-the-builder-components-by-hand)) | `analysis`, `recommendation` (`primary_method`, alternatives), `implementation_guidance`, `metadata` |
| `ToolAssigner` | `steps` (IDs), `execution_plan`, `available_tools` (optional `task_context`) | `assignments` (`subtask_id`, `reason`, and `tool` if one does the step) |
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

### Running the builder components by hand

The first steps, each output feeding the next input:

```python
from openai import OpenAI
from agent_framework.core import PrebuiltAgentComponent, join_contracts

llm_client = OpenAI(base_url="http://localhost:1234/v1", api_key="not-needed")
params = {"model": "local-model"}

def component(name):
    return PrebuiltAgentComponent(name, llm_client, llm_parameters=params)

# Step 1: Decompose the task
decomposition = component("task_decomposer").execute({
    "task_description": "Analyze customer feedback and create report",
    "user_context": "E-commerce company"
})

# Step 2: Design each subtask's data contracts
contracts = component("data_contract_designer").execute({
    "execution_plan": decomposition["execution_plan"],
    "task_context": {
        "task_name": "Feedback report",
        "task_description": "Analyze customer feedback and create report",
        "clarification_history": []
    }
})
# Fill in each subtask's position_in_workflow and data_flow, which the later steps read
contracts = join_contracts(None, contracts, None, decomposition["execution_plan"])

# Step 3: Per subtask, recommend a method and build the prompt
builders = {"RICE": "rice_prompt_builder", "CREATE": "create_prompt_builder"}
for subtask in contracts["enriched_subtasks"]:
    method = component("method_recommender").execute({"subtask_specification": subtask})
    primary = method["recommendation"]["primary_method"]
    builder = component(builders.get(primary, "zero_shot_prompt_builder"))
    prompt = builder.execute({"subtask": subtask, "method_recommendation": method})
    print(subtask["subtask_id"], primary, builder.get_execution_metadata().confidence)
```


### Workflow Builder Pipeline

`WorkflowEngine.build()` runs these components as a meta-workflow; the order and what each step passes on are described in [Using the Workflow Builder](../../docs/guide/building-workflows.md#using-the-workflow-builder).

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

## Troubleshooting

See [SchemaLoader errors](SCHEMA_MANAGEMENT.md#schemaloader-schema_loaderpy) for `$ref` problems.

### LLM Returns Invalid JSON

**Problem**: Component exhausts retries with JSON parse errors

**Solution**:
1. Strengthen system prompt instructions ("Output ONLY valid JSON")
2. Increase max_retries
3. Check LLM temperature (lower = more consistent)

### Low Confidence Scores

**Problem**: Components frequently require human review

**Solution**:
1. Review validation errors - schema may be too strict
2. Improve prompt clarity
3. Adjust confidence threshold in application logic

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
