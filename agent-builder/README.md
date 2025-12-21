# Agent Builder

A comprehensive framework for transforming vague, ambiguous tasks into clear, structured workflows ready for autonomous agent execution. The agent-builder systematically guides tasks through clarification, decomposition, method recommendation, and prompt construction stages.

## Overview

The agent-builder addresses a fundamental challenge in AI automation: bridging the gap between how humans naturally describe tasks and how autonomous agents need them to be specified. It transforms informal task descriptions like "help me analyze customer feedback" into production-ready agent prompts with clear inputs, outputs, methods, and execution plans.

### Core Purpose

- **Transform ambiguity into clarity**: Convert vague requests into detailed specifications
- **Optimize execution strategy**: Match tasks with appropriate prompt engineering methods
- **Enable autonomous execution**: Generate complete, executable agent prompts
- **Ensure output validity**: Automatically fix schema validation errors

## Architecture

```mermaid
flowchart TD
    Start([Vague Task Input]) --> Clarifier[Task Clarifier]

    Clarifier -->|Conversational Q&A| ClarifierOutput[Task Specification]

    ClarifierOutput --> Decomposer[Task Decomposer]

    Decomposer -->|Analyze Complexity| DecomposerOutput{Decomposition Needed?}

    DecomposerOutput -->|No| SingleTask[Single Task]
    DecomposerOutput -->|Yes| MultiTask[Multiple Subtasks]

    SingleTask --> Recommender1[Method Recommender]
    MultiTask --> Recommender2[Method Recommender]
    MultiTask --> Recommender3[Method Recommender]
    MultiTask --> RecommenderN[Method Recommender ...]

    Recommender1 -->|Method Selection| Builder1[Prompt Builder]
    Recommender2 -->|Method Selection| Builder2[Prompt Builder]
    Recommender3 -->|Method Selection| Builder3[Prompt Builder]
    RecommenderN -->|Method Selection| BuilderN[Prompt Builder ...]

    Builder1 --> Validation1{Valid Output?}
    Builder2 --> Validation2{Valid Output?}
    Builder3 --> Validation3{Valid Output?}
    BuilderN --> ValidationN{Valid Output?}

    Validation1 -->|Yes| FinalPrompt1[Ready Prompt 1]
    Validation1 -->|No| Transformer1[Output Transformer]
    Transformer1 --> FinalPrompt1

    Validation2 -->|Yes| FinalPrompt2[Ready Prompt 2]
    Validation2 -->|No| Transformer2[Output Transformer]
    Transformer2 --> FinalPrompt2

    Validation3 -->|Yes| FinalPrompt3[Ready Prompt 3]
    Validation3 -->|No| Transformer3[Output Transformer]
    Transformer3 --> FinalPrompt3

    ValidationN -->|Yes| FinalPromptN[Ready Prompt N]
    ValidationN -->|No| TransformerN[Output Transformer]
    TransformerN --> FinalPromptN

    FinalPrompt1 --> Workflow[Executable Workflow]
    FinalPrompt2 --> Workflow
    FinalPrompt3 --> Workflow
    FinalPromptN --> Workflow

    Workflow --> End([Autonomous Agent Execution])

    style Start fill:#e1f5ff
    style End fill:#d4edda
    style Clarifier fill:#fff3cd
    style Decomposer fill:#fff3cd
    style Recommender1 fill:#fff3cd
    style Recommender2 fill:#fff3cd
    style Recommender3 fill:#fff3cd
    style RecommenderN fill:#fff3cd
    style Builder1 fill:#d1ecf1
    style Builder2 fill:#d1ecf1
    style Builder3 fill:#d1ecf1
    style BuilderN fill:#d1ecf1
    style Transformer1 fill:#f8d7da
    style Transformer2 fill:#f8d7da
    style Transformer3 fill:#f8d7da
    style TransformerN fill:#f8d7da
    style Workflow fill:#d4edda
```

## Components

### 1. Task Clarifier

**Purpose**: Transform vague user input into complete task specifications through conversational dialogue.

**Function**:
- Engages users in targeted Q&A to extract complete information
- Follows structured questioning strategy (input í processing í output í context)
- Validates completeness before proceeding to decomposition
- Produces structured task specification with end-to-end flow definition

**Input**: Natural language task description (any level of detail)

**Output**: JSON task specification including:
- Task summary and detailed description
- End-to-end flow (input source/format, processing operations, output destination/format)
- Context (domain, audience, tone, constraints)
- Clarification history
- Readiness assessment

**Location**: `task-clarifier/`
- `task_clarifier_prompt.md` - Conversational assistant prompt
- `task_clarifier_schema.json` - Output schema definition

---

### 2. Task Decomposer

**Purpose**: Analyze task complexity and decompose into optimal subtasks when beneficial.

**Function**:
- Evaluates whether decomposition improves execution (complexity scoring)
- Identifies distinct operations and natural boundaries
- Creates self-contained subtasks with clear dependencies
- Maps data flow and execution orchestration
- Determines execution type (single_task, sequential, parallel, DAG)

**Input**: Task specification from task-clarifier

**Output**: Decomposition analysis including:
- Complexity score and decomposition reasoning
- Execution plan with subtask specifications
- Each subtask includes: description, operation type, context, dependencies, constraints
- Orchestration notes (parallel opportunities, critical path, error handling)

**Key Decision Criteria**:
- **Decompose if**: Multiple distinct operations, different cognitive domains, complexity e7
- **Keep single if**: Single operation, tightly coupled steps, complexity d3

**Location**: `task-decomposer/`
- `task_decomposer_prompt.md` - Decomposition analysis prompt
- `task_decomposer_schema.json` - Output schema definition

---

### 3. Method Recommender

**Purpose**: Select the optimal prompt engineering method for each subtask.

**Function**:
- Analyzes task characteristics (category, complexity, output requirements)
- Matches tasks to appropriate prompt methods using decision logic
- Provides implementation guidance and confidence assessment
- Suggests alternative methods when confidence is uncertain

**Input**: Subtask specification (from task-decomposer) or simple task description

**Output**: Method recommendation including:
- Task analysis (category, complexity, requirements, assumptions)
- Primary method recommendation with reasoning
- Alternative methods with usage conditions
- Implementation guidance (critical components, pitfalls, iteration suggestions)

**Available Methods**:
- **RICE** (Role, Instructions, Context, Examples) - Structured extraction/transformation
- **CREATE** (Character, Request, Examples, Adjustments, Type, Extras) - Complex analysis/generation
- **Chain-of-Thought** - Reasoning-heavy tasks requiring transparency
- **Few-Shot** - Pattern matching with example-driven learning
- **RTF** (Role, Task, Format) - Straightforward tasks with minimal structure
- **Zero-Shot Direct** - Simple, self-explanatory tasks
- **ReAct** (Reasoning + Acting) - Multi-step tasks requiring tool use

**Location**: `method-recommender/`
- `prompt_method_recommender_prompt.md` - Method selection prompt
- `prompt_method_recommender_schema.json` - Output schema definition

---

### 4. Prompt Builders

**Purpose**: Generate production-ready, executable prompts based on method recommendations.

**Function**:
- Construct complete prompts following the recommended method's structure
- Incorporate subtask specifications, constraints, and context
- Generate appropriate examples and instructions
- Include metadata for execution (model requirements, token estimates)

**Input**: Universal prompt builder input schema containing:
- Subtask specification
- Method recommendation
- Business context (optional)
- Quality requirements (optional)

**Output**: Method-specific structured prompt (JSON format) including:
- Role/character definition
- Detailed instructions
- Context and background information
- Examples demonstrating desired behavior
- Metadata (version, model requirements, configuration)

**Available Builders**:

| Builder | Method | Best For |
|---------|--------|----------|
| `rice_prompt_builder.md` | RICE | Structured extraction, transformation, classification |
| `create_prompt_builder.md` | CREATE | Complex generation, analysis, comprehensive outputs |
| `chain_of_thought_prompt_builder.md` | CoT | Multi-step reasoning, logical deduction |
| `few_shot_prompt_builder.md` | Few-Shot | Pattern matching, style replication |
| `rtf_prompt_builder.md` | RTF | Straightforward tasks with clear requirements |
| `zero_shot_prompt_builder.md` | Zero-Shot | Simple, common tasks |
| `react_prompt_builder.md` | ReAct | Tool-using agents, iterative problem-solving |

**Location**: `prompt-builders/`
- Each builder has a corresponding `*_prompt_builder.md` and `*_output_schema.json`
- `universal_prompt_builder_input_schema.json` - Standard input format for all builders

---

### 5. Output Transformer

**Purpose**: Ensure output validity by transforming invalid JSON into schema-compliant format.

**Function**:
- Analyzes discrepancies between actual output and expected schema
- Intelligently transforms invalid outputs while preserving semantic meaning
- Handles type mismatches, missing fields, extra fields, and constraint violations
- Applies transformation rules systematically

**When Used**: Automatically invoked when any component's output fails schema validation

**Input**:
- Invalid JSON output
- Target JSON schema

**Output**: Valid JSON conforming to target schema

**Transformation Capabilities**:
- Type conversions (string î number, boolean, array)
- Missing field population (with sensible defaults or context inference)
- Extra field removal (when `additionalProperties: false`)
- Nested structure fixing
- Enum/constant correction
- Format validation (dates, URIs, emails)
- Array/string constraint enforcement

**Location**: `output-transformer/`
- `json_schema_transformer_prompt.md` - Comprehensive transformer prompt
- `transformer_prompt_concise.md` - Lightweight version
- `transformer_input_schema.json` - Input schema definition

## Workflow Example

### Input
```
User: "I need to analyze customer feedback"
```

### Stage 1: Task Clarifier
Engages in conversation to extract complete specification:
- What format is the feedback? (CSV survey responses)
- What analysis is needed? (Identify top pain points)
- What output is required? (Executive presentation)
- Any constraints? (Focus on Q4, highlight top 5 issues)

**Output**: Complete task specification with end-to-end flow

### Stage 2: Task Decomposer
Analyzes complexity and determines decomposition strategy:
- Complexity score: 8 (high)
- Identified operations: analysis, research, generation
- Execution type: sequential

**Output**: 3 subtasks
1. Analyze Q4 feedback to identify pain points
2. Research competitor solutions for identified issues
3. Generate executive presentation with recommendations

### Stage 3: Method Recommender (per subtask)
For each subtask, recommends optimal method:
- Subtask 1 (analysis) í **Chain-of-Thought** (reasoning transparency)
- Subtask 2 (research) í **ReAct** (requires tool use for research)
- Subtask 3 (generation) í **CREATE** (comprehensive executive output)

### Stage 4: Prompt Builders (per subtask)
Each subtask gets a complete prompt:
- Subtask 1 í CoT prompt with step-by-step reasoning instructions
- Subtask 2 í ReAct prompt with tool integration and iteration logic
- Subtask 3 í CREATE prompt with character, request, examples, adjustments

### Stage 5: Output Transformer (if needed)
If any builder produces invalid output, transformer fixes it automatically

### Final Output
Executable workflow with 3 production-ready agent prompts, ready for autonomous execution

## Data Flow

```
Vague Task
    ì
[Task Clarifier] í Task Specification (JSON)
    ì
[Task Decomposer] í Execution Plan with Subtasks (JSON)
    ì
[Method Recommender ◊ N] í Method Recommendations (JSON)
    ì
[Prompt Builders ◊ N] í Executable Prompts (JSON)
    ì
[Output Transformer] ê (only if validation fails)
    ì
Ready for Autonomous Agent Execution
```

## Key Features

### Adaptive Decomposition
- Automatically determines if decomposition improves execution
- Avoids over-engineering simple tasks
- Creates optimal subtask granularity (typically 2-5 subtasks)

### Method Optimization
- Matches each subtask to the most suitable prompt engineering method
- Considers task category, complexity, output requirements, and constraints
- Provides fallback alternatives when confidence is low

### Context Preservation
- Inherits constraints (domain, tone, audience) throughout the pipeline
- Maintains data flow clarity with explicit input/output formats
- Preserves original task intent across all transformations

### Error Recovery
- Output transformer ensures schema compliance
- Validates outputs at each stage
- Gracefully handles edge cases and malformed data

## Schema Standards

All components use strict JSON schemas for inputs and outputs, ensuring:
- Type safety and validation
- Consistent data contracts
- Easy integration and testing
- Automatic error detection

## Usage Patterns

### Simple Task (No Decomposition)
```
Vague í Clarify í Single Task í Recommend Method í Build Prompt í Execute
```

### Complex Task (With Decomposition)
```
Vague í Clarify í Decompose í [Recommend í Build] ◊ N í Execute Workflow
```

### Quality Assurance
```
Any Stage í Validation Failed í Transform í Validation Passed í Continue
```

## Design Principles

1. **Clarity over Brevity**: Prefer explicit, detailed specifications over concise ambiguity
2. **Context Preservation**: Maintain domain knowledge, constraints, and intent throughout
3. **Autonomous Execution**: Generate prompts that require no human intervention
4. **Graceful Degradation**: Handle edge cases without failing
5. **Method Agnostic**: Support multiple prompt engineering approaches
6. **Validation First**: Ensure schema compliance at every stage

## Directory Structure

```
agent-builder/
   task-clarifier/
      task_clarifier_prompt.md
      task_clarifier_schema.json
   task-decomposer/
      task_decomposer_prompt.md
      task_decomposer_schema.json
   method-recommender/
      prompt_method_recommender_prompt.md
      prompt_method_recommender_schema.json
   prompt-builders/
      universal_prompt_builder_input_schema.json
      rice_prompt_builder.md
      rice_output_schema.json
      create_prompt_builder.md
      create_output_schema.json
      chain_of_thought_prompt_builder.md
      chain_of_thought_output_schema.json
      few_shot_prompt_builder.md
      few_shot_output_schema.json
      rtf_prompt_builder.md
      rtf_output_schema.json
      zero_shot_prompt_builder.md
      zero_shot_output_schema.json
      react_prompt_builder.md
      react_output_schema.json
   output-transformer/
       json_schema_transformer_prompt.md
       transformer_prompt_concise.md
       transformer_input_schema.json
```

## Benefits

### For Task Creators
- No need to understand prompt engineering
- Natural language input accepted
- Guided clarification process ensures completeness

### For System Architects
- Consistent, reproducible workflow generation
- Clear separation of concerns
- Easy to extend with new prompt methods
- Schema-driven validation

### For Agent Executors
- Unambiguous task specifications
- Optimized prompt methods for each task type
- Complete context and constraints
- Guaranteed valid outputs

## Future Enhancements

- **Iterative Refinement**: Feedback loop from execution results to improve prompts
- **Method Performance Tracking**: Learn which methods work best for which task types
- **Custom Method Support**: Plugin architecture for organization-specific prompt patterns
- **Workflow Optimization**: Automatic parallelization and resource allocation
- **Multi-Modal Support**: Extend to handle image, audio, and video inputs

---

**Version**: 1.0
**Last Updated**: 2024
**Maintained By**: Agent Builder Team
