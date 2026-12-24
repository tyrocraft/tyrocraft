# Agent Framework Prompt Design Guide

## Executive Summary

This document establishes authoritative principles for designing system prompts for AgentComponents. It defines strategies for token efficiency, schema decoupling, and behavior-first prompt design to ensure reliable, maintainable, and efficient agent workflows.

**Core Principle**: System prompts define *behavior and reasoning*—never output structure. The schema is the single source of truth for output format, dynamically injected at runtime.

---

## 1. Architecture Overview

### 1.1 Schema-Prompt Separation

The AgentComponent framework enforces strict separation between prompts and schemas:

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│                         PROMPT-SCHEMA ARCHITECTURE                              │
│                                                                                 │
│   ┌─────────────────────┐                    ┌─────────────────────┐           │
│   │   SYSTEM PROMPT     │                    │   OUTPUT SCHEMA     │           │
│   │   (system.md)       │                    │   (*_output.json)   │           │
│   ├─────────────────────┤                    ├─────────────────────┤           │
│   │ • Role definition   │                    │ • Field structure   │           │
│   │ • Task behavior     │     DECOUPLED      │ • Type constraints  │           │
│   │ • Reasoning process │ ◄─────────────────►│ • Validation rules  │           │
│   │ • Domain context    │                    │ • Enum values       │           │
│   │ • Quality criteria  │                    │ • Required fields   │           │
│   └─────────────────────┘                    └─────────────────────┘           │
│              │                                          │                       │
│              │                                          │                       │
│              ▼                                          ▼                       │
│   ┌─────────────────────────────────────────────────────────────────────────┐  │
│   │                     AgentComponent.execute()                             │  │
│   │                                                                          │  │
│   │   1. Build instruction with schema guidance (auto-generated)             │  │
│   │   2. Set response_format with strict JSON schema                         │  │
│   │   3. Validate output against schema                                      │  │
│   │   4. Retry with progressive guidance escalation                          │  │
│   │                                                                          │  │
│   └─────────────────────────────────────────────────────────────────────────┘  │
│                                                                                 │
└─────────────────────────────────────────────────────────────────────────────────┘
```

### 1.2 What the Framework Handles Automatically

The `AgentComponent.execute()` method automatically:

| Concern | Framework Responsibility | Prompt Should NOT Include |
|---------|-------------------------|---------------------------|
| Output format | `response_format` with strict JSON schema | JSON structure examples |
| Field constraints | Progressive schema guidance injection | Enum values, min/max, patterns |
| Required fields | Schema guidance levels (simple → enhanced → full) | "Required field X" statements |
| Type information | Extracted and formatted from schema | Type declarations |
| Validation | Output validation against schema | Validation rules |
| Retry logic | Automatic retry with correction prompts | Error handling for format |

### 1.3 What Prompts Should Define

System prompts are responsible for:

| Concern | Prompt Responsibility |
|---------|----------------------|
| **Role** | Expertise, perspective, authority level |
| **Reasoning Process** | How to analyze, what steps to follow |
| **Domain Knowledge** | Context, terminology, best practices |
| **Quality Criteria** | What makes output good (not valid) |
| **Edge Cases** | How to handle ambiguity, missing info |
| **Decision Logic** | When to choose X over Y |

---

## 2. Core Design Principles

### 2.1 The Cardinal Rule: Schema Decoupling

> **Never duplicate schema information in prompts. The schema is the single source of truth.**

This ensures:
- No synchronization issues between prompt and schema
- Smaller prompt token footprint
- Automatic adaptation to schema changes
- Cleaner separation of concerns

**Anti-Pattern (DO NOT DO):**
```markdown
## Output Format
Return a JSON object with:
- `analysis.complexity_score`: integer between 1-10
- `analysis.task_category`: one of "extraction", "generation", "analysis"
- `execution_plan.subtasks`: array of subtask objects with id, description...
```

**Correct Pattern:**
```markdown
## Analysis Process
Evaluate the task's complexity by considering:
- Number of distinct operations required
- Depth of domain expertise needed
- Amount of reasoning vs. direct action
```

### 2.2 Behavior-First Design

Define *what the agent should think and do*, not *what it should output*.

| Instead of... | Write... |
|--------------|----------|
| "Return a complexity_score between 1-10" | "Evaluate complexity: 1-3 for single-step tasks, 4-6 for multi-step, 7-10 for complex reasoning chains" |
| "Output must include task_category field" | "Identify the primary operation type: Is this extracting information, generating content, or analyzing data?" |
| "Set requires_decomposition to true/false" | "Determine if the task benefits from decomposition by checking for multiple distinct verbs or output consumers" |

### 2.3 The Right Altitude (Goldilocks Principle)

Find the balance between two failure modes:

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│                         THE ALTITUDE SPECTRUM                                   │
│                                                                                 │
│  TOO LOW (Brittle)              OPTIMAL                    TOO HIGH (Vague)    │
│  ────────────────────────────────────────────────────────────────────────────  │
│                                                                                 │
│  "If the task contains         "Identify tasks with         "Analyze if the    │
│   the word 'and' between        multiple distinct            task is simple    │
│   two verbs, set                operations that could        or complex"       │
│   requires_decomposition        benefit from separate                          │
│   to true"                      prompts"                                       │
│                                                                                 │
│  ✗ Breaks on edge cases        ✓ Clear decision criteria   ✗ No actionable    │
│  ✗ Too mechanical              ✓ Flexible interpretation     guidance         │
│  ✗ Misses intent               ✓ Captures intent           ✗ Inconsistent     │
│                                                               results          │
│                                                                                 │
└─────────────────────────────────────────────────────────────────────────────────┘
```

**Optimal altitude provides:**
- Clear decision criteria without rigid rules
- Flexibility to handle novel inputs
- Consistent interpretation of intent
- Room for model's reasoning capabilities

### 2.4 Token Efficiency

Every token should earn its place. Apply these compression strategies:

**Strategy 1: Semantic Compression**
```markdown
<!-- VERBOSE (42 tokens) -->
When you are analyzing a task, you should carefully consider whether the task
would benefit from being broken down into smaller subtasks that can be
processed separately with their own prompts.

<!-- COMPRESSED (18 tokens) -->
Assess decomposition benefit: Would separate prompts improve subtask execution?
```

**Strategy 2: Structured Sections**
Use consistent section headers to reduce parsing overhead:

```markdown
## Role
[Single focused paragraph]

## Analysis Process
[Numbered steps]

## Decision Logic
[Clear criteria]
```

**Strategy 3: Eliminate Redundancy**
- Don't repeat information across sections
- Don't explain the schema (it's injected)
- Don't provide JSON examples (use behavioral descriptions)

**Token Budget Guidelines:**

| Component Complexity | Target Token Count | Max Token Count |
|---------------------|-------------------|-----------------|
| Simple (single-step) | 500-800 | 1,000 |
| Moderate (multi-step) | 800-1,500 | 2,000 |
| Complex (reasoning-heavy) | 1,500-2,500 | 3,500 |

### 2.5 Trust the Framework

The AgentComponent provides progressive validation and retry:

| Attempt | Guidance Level | What's Injected |
|---------|---------------|-----------------|
| 1 | Simple | Basic constraints (enums, min/max, patterns) |
| 2 | Enhanced | + Types + mandatory/optional flags + the previous answer's errors |
| 3 | Full | + JSON paths + field descriptions |
| 4+ | Full + Correction | + The previous answer; without the input data |

**Implication**: Don't front-load schema details. Let the framework escalate as needed.

---

## 3. Prompt Structure Template

### 3.1 Standard Sections

```markdown
# [Component Name]

## Role
[1-3 sentences defining expertise and perspective]

## Task
[Core objective in 1-2 sentences]

## Analysis Process
[Numbered steps for reasoning]

## Decision Logic
[Clear criteria for key decisions]

## Quality Criteria
[What makes output excellent vs. acceptable]

## Edge Cases
[How to handle ambiguity, missing info, unusual inputs]
```

### 3.2 Section Guidelines

**Role Section:**
- Define specific expertise (not generic "helpful assistant")
- Set authority level and perspective
- Keep to 1-3 sentences

```markdown
## Role
You are a task decomposition specialist who analyzes complex requests to
identify optimal subtask boundaries. Your expertise is in recognizing
natural breakpoints where different prompt strategies would improve execution.
```

**Task Section:**
- Single clear objective
- Action verb at start
- No output format details

```markdown
## Task
Analyze the input task and determine if decomposition would improve execution
quality, then define subtask boundaries with clear data flow.
```

**Analysis Process:**
- Numbered steps
- Concrete actions (not output fields)
- Decision points clearly marked

```markdown
## Analysis Process

1. **Assess Complexity**: Count distinct operations (verbs indicating action)
2. **Identify Boundaries**: Find natural breakpoints where:
   - Output format changes
   - Domain expertise shifts
   - A complete intermediate result exists
3. **Evaluate Benefit**: Compare single-prompt vs. multi-prompt execution
4. **Define Dependencies**: Map data flow between potential subtasks
```

**Decision Logic:**
- Explicit criteria for key decisions
- Avoid magic thresholds unless essential
- Provide reasoning guidance

```markdown
## Decision Logic

**Decompose when:**
- Multiple distinct output consumers exist
- Different cognitive modes required (analysis vs. generation)
- Intermediate validation would catch errors earlier

**Keep as single task when:**
- Operations are tightly coupled (output of A is only useful for B)
- Total complexity is low-to-moderate
- Decomposition overhead exceeds benefit
```

---

## 4. Anti-Patterns to Avoid

### 4.1 Schema Leakage

**Anti-Pattern:**
```markdown
## Output Requirements
You MUST respond with valid JSON containing:
- `decomposition_analysis.requires_decomposition`: boolean
- `decomposition_analysis.complexity_score`: integer 1-10
- `execution_plan.type`: one of "single_task", "sequential", "parallel", "dag"
```

**Why it's wrong:**
- Duplicates schema information
- Goes stale when schema changes
- Wastes tokens
- Conflicts with auto-injected guidance

**Correct approach:** Define the *reasoning* that produces these decisions, not the fields.

### 4.2 JSON Examples in Prompts

**Anti-Pattern:**
```markdown
### Example Output
```json
{
  "analysis": {
    "task_category": "extraction",
    "complexity_score": 5,
    ...
  }
}
```

**Why it's wrong:**
- Massive token waste
- Creates format dependency
- Model may copy structure incorrectly
- Schema changes require prompt updates

**Correct approach:** Use behavioral examples.

```markdown
### Analysis Example
For "Extract contacts and summarize the email thread":
- Identify two operations: extraction + summarization
- Note different output consumers (CRM vs. human reader)
- Conclude: decomposition beneficial
```

### 4.3 Validation Rule Duplication

**Anti-Pattern:**
```markdown
## Constraints
- complexity_score must be between 1 and 10
- task_category must be one of: extraction, generation, transformation...
- All required fields must be present
```

**Why it's wrong:** Schema guidance injection handles this automatically.

**Correct approach:** Define quality criteria instead.

```markdown
## Quality Criteria
- Complexity assessment reflects actual cognitive load, not surface features
- Category selection captures the dominant operation, not every minor step
```

### 4.4 Verbose Role Definitions

**Anti-Pattern:**
```markdown
## Role
You are an expert prompt engineering assistant with over 10 years of experience
in natural language processing, machine learning, and artificial intelligence.
You have deep knowledge of transformer architectures, attention mechanisms,
and the latest research in prompt optimization. You are known for creating
highly effective prompts that maximize model performance while minimizing
token usage. Your expertise spans multiple domains including software
development, data science, and business analytics...
```

**Why it's wrong:** Excessive detail doesn't improve performance; it wastes tokens.

**Correct approach:**
```markdown
## Role
You are a task decomposition specialist focused on identifying optimal subtask
boundaries for multi-step agent workflows.
```

### 4.5 Over-Specification

**Anti-Pattern:**
```markdown
## Processing Steps
1. Read the first word of the task description
2. If it's a verb, classify the task type
3. Count the number of commas to estimate complexity
4. If there are more than 3 commas, set requires_decomposition to true
...
```

**Why it's wrong:** Brittle logic that breaks on edge cases.

**Correct approach:**
```markdown
## Analysis Process
1. Identify the primary operations requested
2. Assess if operations have natural boundaries
3. Determine if decomposition would improve execution
```

---

## 5. Structural Patterns

### 5.1 When to Use Sections

| Content Type | Section Format | Example |
|-------------|---------------|---------|
| Role/Identity | Single paragraph | `## Role` |
| Processes | Numbered list | `## Analysis Process` |
| Decisions | Conditional blocks | `## Decision Logic` |
| Domain knowledge | Bullet points | `## Context` |
| Edge cases | Conditional + action | `## Edge Cases` |

### 5.2 Signaling Importance

Use consistent markers for priority:

```markdown
**Critical**: Information that must not be ignored
**Note**: Helpful context that aids understanding
**Avoid**: Common mistakes to prevent
```

### 5.3 When to Include Examples

Include behavioral examples (not JSON) when:
- The reasoning process is non-obvious
- Edge cases need illustration
- Decision boundaries are subtle

Format:
```markdown
### Example: Complex Task Decomposition

**Input**: "Analyze sales data, identify trends, and create executive presentation"

**Analysis**:
- Three distinct verbs: analyze, identify, create
- Output format changes: data → insights → slides
- Different expertise: data analysis vs. visualization

**Conclusion**: Decompose into 3 subtasks with sequential dependency
```

---

## 6. Component-Specific Guidelines

### 6.1 Task Decomposer

**Focus on:**
- Complexity assessment criteria
- Boundary identification heuristics
- Dependency mapping logic

**Avoid:**
- Subtask schema structure
- Specific field names
- Execution plan format

### 6.2 Method Recommender

**Focus on:**
- Method selection criteria
- Task-to-method matching logic
- Confidence assessment reasoning

**Avoid:**
- Method enum values (in schema)
- Recommendation field structure
- Output format specification

### 6.3 Prompt Builders (RICE, CoT, Few-Shot, etc.)

**Focus on:**
- Prompt construction methodology
- Section purpose and content
- Quality criteria for generated prompts

**Avoid:**
- Output JSON structure
- Field-by-field specifications
- Metadata field details

### 6.4 Data Contract Designer

**Focus on:**
- Schema design principles
- Source mapping logic
- Validation reasoning

**Avoid:**
- Contract schema structure
- JSON Schema syntax details
- Specific field names

---

## 7. Token Optimization Techniques

### 7.1 Compression Checklist

Before finalizing a prompt, verify:

- [ ] No schema field names mentioned
- [ ] No JSON structure examples
- [ ] No type declarations (string, integer, array)
- [ ] No validation rules (min, max, pattern)
- [ ] No enum value lists
- [ ] No "required field" statements
- [ ] Role section under 100 tokens
- [ ] No redundancy between sections
- [ ] Every paragraph serves clear purpose

### 7.2 Before/After Compression Examples

**Example 1: Task Decomposer**

Before (2,847 tokens - excerpted):
```markdown
## Output Requirements
You MUST respond with ONLY valid JSON conforming to the provided output schema.

**Key requirements:**
- Output must be valid JSON only - no markdown, no explanations outside JSON
- All required fields must be present
- All field values must match their expected types and constraints
- Enum values must match exactly as defined in the schema

**If no decomposition needed:**
- `execution_plan.subtasks` will contain exactly ONE subtask
- That subtask wraps the original task with appropriate context
- `execution_plan.type` will be "single_task"

## Critical Rules
1. **ALWAYS output valid JSON only** - conform to output schema
2. **Subtask descriptions must be self-contained**
3. **Dependencies must be valid** - no circular dependencies
...

## Example Outputs
### Example 1: Simple Task (No Decomposition)
**Input:** "Summarize this research paper in 3 bullet points"
**Output:**
```json
{
  "decomposition_analysis": {
    "requires_decomposition": false,
    "complexity_score": 2,
    ...
  }
}
```
```

After (892 tokens):
```markdown
## Analysis Process

### Step 1: Assess Complexity
Evaluate decomposition signals:

**Decompose when:**
- Multiple distinct verbs with different operations
- Different output consumers or formats
- Mixed domains requiring different expertise

**Keep single when:**
- Tightly coupled operations
- Single cognitive mode throughout
- Simple, direct task

### Step 2: Define Boundaries
For decomposition, identify:
- Natural completion points
- Data transformation boundaries
- Expertise transition points

### Step 3: Map Dependencies
Define execution order:
- Sequential: each step needs prior output
- Parallel: independent operations
- DAG: complex dependencies

## Edge Cases

**Vague input**: Note insufficient detail; avoid over-decomposing
**Over-complex**: Flag if >7 subtasks needed; suggest phased approach
```

### 7.3 Token Counting Verification

Use this command to verify token count:

```bash
# Approximate token count (words × 1.3)
wc -w agent_framework/prompts/{component}/system.md | awk '{print $1 * 1.3}'
```

---

## 8. Quality Assurance

### 8.1 Prompt Review Checklist

**Structure:**
- [ ] Clear section hierarchy
- [ ] Role section is focused (1-3 sentences)
- [ ] Analysis process uses numbered steps
- [ ] Decision logic has explicit criteria

**Schema Decoupling:**
- [ ] No field names from output schema
- [ ] No JSON structure examples
- [ ] No type/constraint specifications
- [ ] No enum value lists

**Token Efficiency:**
- [ ] Under target token count for complexity level
- [ ] No redundant content across sections
- [ ] No verbose explanations of obvious points
- [ ] Every section serves clear purpose

**Behavioral Focus:**
- [ ] Defines reasoning process, not output structure
- [ ] Explains "how to think," not "what to return"
- [ ] Provides decision criteria, not field mappings

### 8.2 Testing Prompts

When testing refactored prompts:

1. **Consistency Test**: Run same input 3 times; outputs should show consistent reasoning
2. **Edge Case Test**: Test with ambiguous/minimal inputs
3. **Quality Test**: Verify output quality matches previous version
4. **Token Comparison**: Measure reduction vs. baseline

---

## 9. Migration Guide

### 9.1 Refactoring Existing Prompts

**Step 1: Identify Schema Leakage**
- Search for field names from `*_output_schema.json`
- Find JSON code blocks
- Locate type declarations and constraints

**Step 2: Remove Schema Content**
- Delete "Output Format" / "Output Requirements" sections
- Remove JSON examples
- Delete validation rules that duplicate schema

**Step 3: Replace with Behavior**
- Convert "return X field" to "assess X quality"
- Convert "X must be one of [a,b,c]" to "decide between X approaches"
- Convert format rules to reasoning guidance

**Step 4: Compress**
- Apply token optimization techniques
- Remove redundancy
- Verify target token count

### 9.2 Migration Checklist

For each component prompt:

- [ ] Removed "Output Format" section
- [ ] Removed "Output Requirements" section
- [ ] Removed "Critical Rules" about JSON format
- [ ] Removed JSON example outputs
- [ ] Removed enum value listings
- [ ] Removed type specifications
- [ ] Removed validation rule duplications
- [ ] Added/refined "Analysis Process" section
- [ ] Added/refined "Decision Logic" section
- [ ] Verified token reduction (target: 40-60% reduction)
- [ ] Tested with sample inputs
- [ ] Verified output quality maintained

---

## 10. Reference

### 10.1 Quick Reference Card

```
╔═══════════════════════════════════════════════════════════════════════════════╗
║                    PROMPT DESIGN QUICK REFERENCE                              ║
╠═══════════════════════════════════════════════════════════════════════════════╣
║                                                                               ║
║  RULE 1: Never mention output schema fields, types, or constraints            ║
║  RULE 2: Define behavior and reasoning, not output structure                  ║
║  RULE 3: Keep role section to 1-3 focused sentences                           ║
║  RULE 4: Use numbered steps for analysis processes                            ║
║  RULE 5: Provide decision criteria, not field mappings                        ║
║                                                                               ║
║  TOKEN TARGETS:                                                               ║
║    Simple tasks:   500-1,000 tokens                                           ║
║    Moderate tasks: 800-2,000 tokens                                           ║
║    Complex tasks:  1,500-3,500 tokens                                         ║
║                                                                               ║
║  STANDARD SECTIONS:                                                           ║
║    1. Role (identity + expertise)                                             ║
║    2. Task (core objective)                                                   ║
║    3. Analysis Process (numbered steps)                                       ║
║    4. Decision Logic (explicit criteria)                                      ║
║    5. Quality Criteria (what makes output excellent)                          ║
║    6. Edge Cases (handling ambiguity)                                         ║
║                                                                               ║
║  PROHIBITED:                                                                  ║
║    ✗ JSON structure examples                                                  ║
║    ✗ Output field specifications                                              ║
║    ✗ Type declarations (string, integer, array)                               ║
║    ✗ Constraint duplications (enum values, min/max)                           ║
║    ✗ Validation rule statements                                               ║
║    ✗ "Required field" declarations                                            ║
║                                                                               ║
╚═══════════════════════════════════════════════════════════════════════════════╝
```

### 10.2 Version History

| Version | Date | Changes |
|---------|------|---------|
| 1.0.0 | 2025-12-31 | Initial prompt design guide |

---

## 11. Sources and Research

This guide incorporates best practices from:

- [Anthropic Context Engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents): "Find the smallest set of high-signal tokens that maximize the likelihood of your desired outcome"
- [OpenAI Structured Outputs](https://platform.openai.com/docs/guides/structured-outputs): Schema enforcement via `response_format`
- [Claude Prompting Best Practices](https://docs.claude.com/en/docs/build-with-claude/prompt-engineering/claude-4-best-practices): Claude 4.x models respond well to clear, explicit instructions
- [Google ADK Architecture](https://developers.googleblog.com/architecting-efficient-context-aware-multi-agent-framework-for-production/): Separate storage from presentation; explicit transformations
- [12-Factor Agent](https://www.learn-agentic-ai.com/en/blog/12-factor-agents-building-reliable-llm-applications): LLMs are pure functions—tokens in, tokens out

---

*This document is the authoritative source for prompt design decisions in the Agent Framework.*
