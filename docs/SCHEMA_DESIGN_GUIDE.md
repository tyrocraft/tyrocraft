# Agent Framework Schema Design Guide

## Executive Summary

This document establishes the authoritative schema architecture for the Agent Framework. It defines strict dependency rules, composition patterns, and migration guidelines to ensure a maintainable, scalable, and circular-dependency-free schema ecosystem.

**Core Principle**: Schemas reference DOWNWARD only. Higher-level components reference lower-level components, never vice versa.

---

## 1. Architecture Overview

### 1.1 Component Pipeline

The Agent Framework follows a strict unidirectional data flow:

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│                           COMPONENT DEPENDENCY FLOW                             │
│                                                                                 │
│   (Task_clarifier) ──▶ Task_decomposer ──▶ ┌─────────────────────────────────┐  │
│                                            │  data_contract_designer         │  │
│                                            │          │                      │  │
│                                            │          ▼                      │  │
│                                            │  method_recommender             │  │
│                                            │          │                      │  │
│                                            │          ▼                      │  │
│                                            │  prompt_builder                 │  │
│                                            │          │                      │  │
│                                            │          ▼                      │  │
│                                            │  model_recommender              │  │
│                                            └──────────────┬──────────────────┘  │
│                                                           │                     │
│                                                           ▼                     │
│                                                  workflow_definition            │
│                                                                                 │
└─────────────────────────────────────────────────────────────────────────────────┘
```

**Dependency Direction**: Arrows indicate allowed reference direction. A component may only reference components to its LEFT (upstream) in this flow.

### 1.2 Schema Hierarchy Levels

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│  LEVEL 0: ATOMIC FOUNDATIONS                                                    │
│  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐                              │
│  │  enums.json │  │ fields.json │  │metadata.json│                              │
│  └─────────────┘  └─────────────┘  └─────────────┘                              │
│  • Zero internal dependencies (enums)                                           │
│  • Single-level references only (fields → enums, metadata → enums)              │
│  • Pure value types and atomic definitions                                      │
├─────────────────────────────────────────────────────────────────────────────────┤
│  LEVEL 1: PRIMITIVE PATTERNS                                                    │
│  ┌─────────────────┐  ┌──────────────────┐  ┌─────────────────────┐             │
│  │ confidence.json │  │ data_contract.json│  │method_recommendation│             │
│  └─────────────────┘  └──────────────────┘  └─────────────────────┘             │
│  • Reference only Level 0                                                       │
│  • Simple composite patterns                                                    │
├─────────────────────────────────────────────────────────────────────────────────┤
│  LEVEL 2: COMPOSITE STRUCTURES                                                  │
│  ┌──────────────────┐  ┌─────────────────┐  ┌───────────────────┐               │
│  │ orchestration.json│  │   subtask.json  │  │workflow_primitives│               │
│  └──────────────────┘  └─────────────────┘  └───────────────────┘               │
│  • Reference Level 0-1                                                          │
│  • Complex composite patterns for task/workflow building blocks                 │
├─────────────────────────────────────────────────────────────────────────────────┤
│  LEVEL 3: COMPONENT SCHEMAS (Input/Output)                                      │
│  ┌─────────────────────────────────────────────────────────────────────────┐    │
│  │ task_decomposer_input/output, data_contract_designer_input/output,      │    │
│  │ prompt_method_recommender_input/output, prompt_builder_input/output,    │    │
│  │ model_recommender_input/output                                          │    │
│  └─────────────────────────────────────────────────────────────────────────┘    │
│  • Reference Level 0-2 (common schemas)                                         │
│  • Reference upstream component outputs (per pipeline flow)                     │
├─────────────────────────────────────────────────────────────────────────────────┤
│  LEVEL 4: WORKFLOW DEFINITION                                                   │
│  ┌─────────────────────────────────────────────────────────────────────────┐    │
│  │                     workflow_definition_schema.json                      │    │
│  └─────────────────────────────────────────────────────────────────────────┘    │
│  • Reference all levels below                                                   │
│  • Highest level orchestration schema                                           │
│  • Assembles complete workflow from all component outputs                       │
└─────────────────────────────────────────────────────────────────────────────────┘
```

---

## 2. Dependency Rules

### 2.1 The Cardinal Rule

> **References flow DOWNWARD only. Higher-level schemas reference lower-level schemas, never the reverse.**

This ensures:
- No circular dependencies
- Clear ownership of definitions
- Predictable schema resolution
- Maintainable evolution

### 2.2 Common Schema Reference Rules

Common schemas (in `/schemas/common/`) are **shared building blocks** available to all component schemas. However, they have their own internal hierarchy:

| Source Schema | May Reference |
|---------------|---------------|
| `enums.json` | Nothing (foundation) |
| `fields.json` | `enums.json` |
| `metadata.json` | `enums.json` |
| `confidence.json` | `enums.json` |
| `decomposition_context.json` | `enums.json` |
| `data_contract.json` | `enums.json`, `fields.json` |
| `method_recommendation.json` | `enums.json`, `orchestration.json` |
| `orchestration.json` | `enums.json`, `metadata.json` |
| `subtask.json` | `enums.json`, `fields.json`, `decomposition_context.json` |
| `workflow.json` | `enums.json`, `fields.json`, `orchestration.json`, `decomposition_context.json`, `subtask.json` |

### 2.3 Component Schema Reference Rules

Component schemas follow the pipeline dependency flow:

| Component | May Reference (Common) | May Reference (Components) |
|-----------|------------------------|---------------------------|
| `task_clarifier` | All common schemas | None |
| `task_decomposer` | All common schemas | `task_clarifier` output |
| `data_contract_designer` | All common schemas | `task_decomposer` output |
| `method_recommender` | All common schemas | `task_decomposer`, `data_contract_designer` output |
| `prompt_builder` | All common schemas | All upstream outputs |
| `model_recommender` | All common schemas | All upstream outputs |
| `workflow_definition` | All common schemas | All component outputs |

### 2.4 Forbidden References

The following reference patterns are **STRICTLY PROHIBITED**:

```
✗ task_decomposer → data_contract_designer
✗ task_decomposer → method_recommender
✗ task_decomposer → prompt_builder
✗ task_decomposer → model_recommender
✗ task_decomposer → workflow_definition
✗ data_contract_designer → method_recommender
✗ data_contract_designer → prompt_builder
✗ data_contract_designer → model_recommender
✗ data_contract_designer → workflow_definition
✗ method_recommender → prompt_builder
✗ method_recommender → model_recommender
✗ method_recommender → workflow_definition
✗ prompt_builder → model_recommender
✗ prompt_builder → workflow_definition
✗ model_recommender → workflow_definition
✗ Any component → component upstream (reverse flow)
```

### 2.5 Allowed References

```
✓ Any component → common/* schemas
✓ workflow_definition → all component outputs
✓ model_recommender → prompt_builder output
✓ prompt_builder → method_recommender output
✓ prompt_builder → data_contract_designer output
✓ method_recommender → data_contract_designer output
✓ method_recommender → task_decomposer output
✓ data_contract_designer → task_decomposer output
```

---

## 3. Schema Composition Patterns

### 3.1 Additive Enhancement Pattern

When downstream components need to enhance data from upstream components, they **ADD** fields rather than redefine:

```json
// CORRECT: Additive enhancement in method_recommender
{
  "subtask_with_method": {
    "allOf": [
      { "$ref": "common/subtask.json#/$defs/subtask_specification" },
      {
        "type": "object",
        "properties": {
          "recommended_method": { "$ref": "common/enums.json#/$defs/prompt_method" },
          "method_reasoning": { "type": "string" }
        }
      }
    ]
  }
}

// WRONG: Redefining subtask fields
{
  "subtask_with_method": {
    "type": "object",
    "properties": {
      "description": { "type": "string" },  // ✗ Redefined!
      "operation_type": { "type": "string" },  // ✗ Redefined!
      "recommended_method": { "$ref": "common/enums.json#/$defs/prompt_method" }
    }
  }
}
```

### 3.2 Schema Composition Using allOf

Use `allOf` to compose schemas without duplication:

```json
{
  "$defs": {
    "enhanced_subtask": {
      "allOf": [
        { "$ref": "common/subtask.json#/$defs/subtask_core" },
        {
          "type": "object",
          "required": ["id", "estimated_complexity"],
          "properties": {
            "id": { "$ref": "common/fields.json#/$defs/identifier" },
            "estimated_complexity": { "$ref": "common/enums.json#/$defs/complexity_level" }
          }
        }
      ]
    }
  }
}
```

### 3.3 Reference vs. Inline

**Use References ($ref) when:**
- The definition is reusable across multiple schemas
- The definition belongs to a lower level in the hierarchy
- You want single-source-of-truth for the structure

**Use Inline definitions when:**
- The structure is specific to this schema only
- The structure will never be reused
- Adding to common would create unnecessary coupling

---

## 4. Data Flow Contract

### 4.1 Pipeline Data Contract

Each component in the pipeline has a strict input/output contract:

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                         COMPONENT DATA CONTRACTS                            │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│  task_clarifier                                                             │
│  ├─ INPUT:  user_request, context                                          │
│  └─ OUTPUT: clarified_task, requirements, constraints, ambiguities         │
│                      │                                                      │
│                      ▼                                                      │
│  task_decomposer                                                            │
│  ├─ INPUT:  task_description, user_context (optionally from clarifier)     │
│  └─ OUTPUT: decomposition_analysis, execution_plan[subtasks], metadata     │
│                      │                                                      │
│                      ▼                                                      │
│  data_contract_designer                                                     │
│  ├─ INPUT:  execution_plan (from decomposer), task_context                 │
│  └─ OUTPUT: workflow_id, data_contracts[input/output per subtask]          │
│                      │                                                      │
│                      ▼                                                      │
│  method_recommender                                                         │
│  ├─ INPUT:  subtask_specification, preferences (optional)                  │
│  └─ OUTPUT: analysis, recommendation, implementation_guidance              │
│                      │                                                      │
│                      ▼                                                      │
│  prompt_builder                                                             │
│  ├─ INPUT:  subtask_package, data_contract, method_recommendation          │
│  └─ OUTPUT: prompt (system_message, user_template), orchestration          │
│                      │                                                      │
│                      ▼                                                      │
│  model_recommender                                                          │
│  ├─ INPUT:  orchestration_requirements, available_models                   │
│  └─ OUTPUT: recommendation (model, params, reasoning)                      │
│                      │                                                      │
│                      ▼                                                      │
│  workflow_definition                                                        │
│  ├─ INPUT:  All upstream outputs                                           │
│  └─ OUTPUT: Complete workflow specification with nodes, mappings, config   │
│                                                                             │
└─────────────────────────────────────────────────────────────────────────────┘
```

### 4.2 Output-to-Input Mapping

Downstream components consume upstream outputs:

| Downstream Component | Consumes From |
|---------------------|---------------|
| `task_decomposer` | `task_clarifier.clarified_task` (optional) |
| `data_contract_designer` | `task_decomposer.execution_plan` |
| `method_recommender` | `task_decomposer.execution_plan.subtasks[].subtask` |
| `prompt_builder` | `data_contract_designer.data_contracts`, `method_recommender.recommendation` |
| `model_recommender` | `prompt_builder.orchestration.model_requirements` |
| `workflow_definition` | All upstream outputs assembled |

---

## 5. Common Schema Design Principles

### 5.1 Atomicity Principle

Common schemas should define the smallest reusable units:

```json
// GOOD: Atomic definition
{
  "$defs": {
    "identifier": {
      "type": "string",
      "pattern": "^(task|subtask)_[0-9]+$"
    }
  }
}

// BAD: Too large, should be split
{
  "$defs": {
    "subtask_with_everything": {
      "type": "object",
      "properties": {
        "id": { ... },
        "description": { ... },
        "operation_type": { ... },
        "complexity": { ... },
        "method_recommendation": { ... },  // ✗ Belongs to method_recommender
        "prompt": { ... },                  // ✗ Belongs to prompt_builder
        "model": { ... }                    // ✗ Belongs to model_recommender
      }
    }
  }
}
```

### 5.2 Single Responsibility

Each common schema file should have a clear, focused responsibility:

| File | Responsibility |
|------|---------------|
| `enums.json` | All enumeration types |
| `fields.json` | Atomic field definitions with validation |
| `metadata.json` | Metadata patterns (timestamps, versions, tags) |
| `confidence.json` | Confidence scoring patterns |
| `decomposition_context.json` | Shared primitives for subtask/workflow decomposition context |
| `data_contract.json` | Input/output contract structures |
| `method_recommendation.json` | Method selection patterns |
| `orchestration.json` | Model requirements and execution config |
| `subtask.json` | Subtask specification patterns |
| `workflow.json` | Workflow primitive structures |

### 5.3 Stability Layers

Lower levels change less frequently than higher levels:

```
MOST STABLE    ▲  enums.json, fields.json
               │  metadata.json, confidence.json, decomposition_context.json
               │  orchestration.json, data_contract.json
               │  subtask.json, workflow.json
               │  Component input/output schemas
LEAST STABLE   ▼  workflow_definition_schema.json
```

---

## 6. Naming Conventions

### 6.1 File Naming

```
Schema files:
  {component_name}_input_schema.json
  {component_name}_output_schema.json

Common schemas:
  {concept}.json  (e.g., enums.json, subtask.json)
```

### 6.2 Definition Naming

```json
{
  "$defs": {
    // Noun for types
    "identifier": { ... },
    "subtask_specification": { ... },

    // Adjective_noun for variants
    "execution_dependencies": { ... },
    "inherited_constraints": { ... },

    // Compound for specialized
    "subtask_designer_input": { ... },
    "workflow_node": { ... }
  }
}
```

### 6.3 Property Naming

Use `snake_case` consistently:

```json
{
  "properties": {
    "task_description": { ... },
    "execution_plan": { ... },
    "workflow_input": { ... },
    "is_final_step": { ... }
  }
}
```

---

## 7. Validation & Enforcement

### 7.1 Schema Validation Checks

Before merging schema changes, verify:

1. **Circular Dependency Check**: No cycles in $ref resolution
2. **Level Adherence**: References only to same or lower levels
3. **Pipeline Flow**: Component references follow pipeline order
4. **Common Isolation**: Common schemas don't reference components
5. **No Redefinition**: Fields aren't duplicated across schemas

### 7.2 Automated Validation

Implement CI checks for:

```bash
# Check for circular dependencies
npm run schema:check-cycles

# Verify reference direction
npm run schema:check-flow

# Validate all schemas compile
npm run schema:validate

# Check for duplicate definitions
npm run schema:check-duplicates
```

---

## 8. Evolution Guidelines

### 8.1 Adding New Fields

**To a Common Schema:**
1. Ensure it belongs at the atomicity level of that file
2. Verify no higher-level schema already defines it
3. Use enums from enums.json when possible
4. Add to $defs with clear documentation

**To a Component Schema:**
1. Check if it could be reusable → add to common instead
2. If specific to component, add inline
3. Ensure it doesn't duplicate common definitions

### 8.2 Modifying Existing Fields

1. **Non-breaking**: Add optional properties, expand enums
2. **Breaking**: Change required, modify types, rename fields
3. Version bump required for breaking changes
4. Provide migration path in changelog

### 8.3 Deprecating Fields

```json
{
  "properties": {
    "old_field": {
      "type": "string",
      "deprecated": true,
      "description": "DEPRECATED: Use new_field instead. Will be removed in v2.0"
    }
  }
}
```

---

## 9. Current Implementation Analysis

### 9.1 Compliance Status

| Rule | Status | Notes |
|------|--------|-------|
| Common schemas use only allowed references | ✅ COMPLIANT | Resolved via `decomposition_context.json` extraction (see §10.1) |
| Component schemas follow pipeline flow | ✅ COMPLIANT | Task decomposer now outputs only decomposition; workflow context added by data_contract_designer (see §10.2) |
| No circular dependencies | ✅ COMPLIANT | Bidirectional reference resolved via `decomposition_context.json` |
| All enums in enums.json | ✅ COMPLIANT | |
| All atomic fields in fields.json | ✅ COMPLIANT | |
| task_clarifier exists | ❌ MISSING | Not yet implemented |

### 9.2 Identified Issues

#### Issue 1: Bidirectional Common Schema Reference ✅ RESOLVED

**Problem**: `subtask.json` and `workflow.json` referenced each other.

```
[BEFORE - NOW RESOLVED]
subtask.json ──references──▶ workflow.json#/$defs/execution_dependencies
subtask.json ──references──▶ workflow.json#/$defs/position_in_workflow
workflow.json ──references──▶ subtask.json#/$defs/subtask_specification
```

**Resolution Applied** (Migration §10.1 COMPLETED):
- Created `decomposition_context.json` with shared primitives
- `subtask.json` now references `decomposition_context.json` (not `workflow.json`)
- `workflow.json` re-exports from `decomposition_context.json` for backwards compatibility
- `workflow.json` → `subtask.json` is one-way reference (allowed)

**Current Reference Pattern**:
```
decomposition_context.json (Level 1)
       ▲           ▲
       │           │
subtask.json   workflow.json (Level 2)
                   │
                   ▼
           subtask.json#/$defs/subtask_specification (one-way, allowed)
```

#### Issue 2: Task Decomposer Outputs Workflow Context ✅ RESOLVED

**Problem**: `task_decomposer_output_schema.json` included workflow-specific structures:
- `position_in_workflow`
- `data_flow_dependencies`
- `inherited_constraints`
- `orchestration_hints`

**Impact**: Task decomposer was doing more than decomposition; it was pre-populating workflow orchestration data that should be added downstream.

**Resolution Applied** (Migration §10.2 COMPLETED):
- Refactored `task_decomposer_output_schema.json` to focus only on decomposition:
  - Simplified `execution_plan.subtasks` to use only `subtask_decomposition` without nested context
  - Replaced `orchestration_notes` with simple `dependency_graph` (edges + parallel_groups)
  - Removed all workflow context fields (position, data_flow, orchestration_hints, inherited_constraints)
- Enhanced `data_contract_designer_output_schema.json` with `enriched_subtasks`:
  - Uses `allOf` to compose `subtask_decomposition` with workflow context
  - Adds `position_in_workflow`, `data_flow`, `orchestration_hints`, `inherited_constraints`
  - Includes `input_contract` and `output_contract` directly on each enriched subtask

**Current Architecture**:
```
task_decomposer outputs:
  ├─ decomposition_analysis
  ├─ execution_plan (type + subtask_decomposition[])
  ├─ dependency_graph (edges + parallel_groups)
  └─ metadata

data_contract_designer adds:
  └─ enriched_subtasks (subtask_decomposition + workflow context + contracts)
```

#### Issue 3: Missing Task Clarifier

**Problem**: `task_clarifier` component is not implemented but is part of the canonical flow.

**Impact**: User inputs go directly to task_decomposer without clarification step.

**Resolution**: See Migration Path §10.3

---

## 10. Migration Path

### 10.1 Resolve Bidirectional Common Schema References ✅ COMPLETED

> **Status**: Migration completed on 2024-12-31. See Issue 1 in §9.2 for details.

**What Was Done:**

1. **Phase 1 - Extract Shared Primitives**: Created `common/decomposition_context.json` with:
   - `execution_dependencies`
   - `position_in_workflow`
   - `data_flow_dependencies`
   - `orchestration_hints`
   - `inherited_constraints`

2. **Phase 2 - Update References**:
   - `subtask.json` now references `decomposition_context.json` for shared primitives
   - `workflow.json` re-exports primitives from `decomposition_context.json` for backwards compatibility

3. **Phase 3 - Verified No Bidirectional References**:
   - `subtask.json` references: `fields.json`, `enums.json`, `decomposition_context.json`
   - `workflow.json` references: `fields.json`, `enums.json`, `orchestration.json`, `decomposition_context.json`, `subtask.json` (one-way)
   - No circular dependencies exist

### 10.2 Refactor Task Decomposer Output ✅ COMPLETED

> **Status**: Migration completed on 2024-12-31. See Issue 2 in §9.2 for details.

**What Was Done:**

1. **Phase 1 - Refactored Task Decomposer Output**:
   - Simplified `execution_plan.subtasks` to directly reference `subtask_decomposition`
   - Replaced `orchestration_notes` with `dependency_graph` containing:
     - `edges`: Array of `{from, to}` objects for dependency edges
     - `parallel_groups`: Arrays of subtask IDs that can execute in parallel
   - Removed all workflow context from decomposer output:
     - No `position_in_workflow`
     - No `data_flow_dependencies`
     - No `inherited_constraints`
     - No `orchestration_hints`

2. **Phase 2 - Enhanced Data Contract Designer**:
   - Added `enriched_subtasks` array using `allOf` composition:
     - Base: `common/subtask.json#/$defs/subtask_decomposition`
     - Added: `position_in_workflow`, `data_flow`, `orchestration_hints`
     - Added: `inherited_constraints` (optional)
     - Added: `input_contract`, `output_contract`
   - Kept existing `data_contracts` array for backwards compatibility

3. **Verified Clean Separation of Concerns**:
   - Task decomposer: Analyzes task, identifies subtasks, determines execution order
   - Data contract designer: Enriches subtasks with workflow context, defines formal contracts

**Schema Structure Summary**:

```json
// task_decomposer_output_schema.json
{
  "decomposition_analysis": { /* analysis flags and reasoning */ },
  "execution_plan": {
    "type": "sequential|parallel|dag|single_task",
    "subtasks": [{ "$ref": "subtask_decomposition" }]
  },
  "dependency_graph": {
    "edges": [{ "from": "subtask_1", "to": "subtask_2" }],
    "parallel_groups": [["subtask_1", "subtask_2"]]
  },
  "metadata": { /* timestamp, version */ }
}

// data_contract_designer_output_schema.json
{
  "workflow_id": "...",
  "enriched_subtasks": [{
    // From subtask_decomposition
    "id": "subtask_1",
    "description": "...",
    "operation_type": "...",
    "estimated_complexity": "...",
    // Added by data_contract_designer
    "position_in_workflow": { /* step_number, total_steps, is_final_step */ },
    "data_flow": { /* input_from, output_to, formats */ },
    "orchestration_hints": { /* can_fail_gracefully, critical, parallel */ },
    "inherited_constraints": { /* domain, tone, audience, etc. */ },
    "input_contract": { /* sources, schema */ },
    "output_contract": { /* schema, consumed_by, is_final_output */ }
  }],
  "data_contracts": [/* legacy format */],
  "validation_report": { /* validation results */ },
  "metadata": { /* contract metadata */ }
}
```

### 10.3 Implement Task Clarifier

**Phase 1: Create Schema Files**

```json
// task_clarifier_input_schema.json
{
  "$schema": "http://json-schema.org/draft-07/schema#",
  "title": "Task Clarifier Input",
  "type": "object",
  "required": ["user_request"],
  "properties": {
    "user_request": {
      "type": "string",
      "description": "Raw user request/task description"
    },
    "context": {
      "type": "object",
      "properties": {
        "domain": { "type": "string" },
        "previous_interactions": { "type": "array", "items": { "type": "string" } },
        "user_expertise": { "$ref": "common/enums.json#/$defs/expertise_level" }
      }
    }
  }
}
```

```json
// task_clarifier_output_schema.json
{
  "$schema": "http://json-schema.org/draft-07/schema#",
  "title": "Task Clarifier Output",
  "type": "object",
  "required": ["clarified_task", "requirements"],
  "properties": {
    "clarified_task": {
      "type": "string",
      "description": "Clarified, unambiguous task description"
    },
    "requirements": {
      "type": "array",
      "items": { "type": "string" },
      "description": "Explicit requirements extracted from request"
    },
    "constraints": {
      "type": "array",
      "items": { "type": "string" },
      "description": "Identified constraints on the solution"
    },
    "ambiguities": {
      "type": "array",
      "items": {
        "type": "object",
        "properties": {
          "aspect": { "type": "string" },
          "options": { "type": "array", "items": { "type": "string" } },
          "assumption": { "type": "string" }
        }
      },
      "description": "Ambiguities found and assumptions made"
    },
    "scope": {
      "type": "object",
      "properties": {
        "included": { "type": "array", "items": { "type": "string" } },
        "excluded": { "type": "array", "items": { "type": "string" } }
      }
    },
    "clarification_needed": {
      "type": "boolean",
      "description": "Whether user clarification is recommended"
    },
    "clarification_questions": {
      "type": "array",
      "items": { "type": "string" },
      "description": "Questions to ask user if clarification needed"
    }
  }
}
```

**Phase 2: Update Task Decomposer Input**

```json
// task_decomposer_input_schema.json (updated)
{
  "properties": {
    "task_description": {
      "oneOf": [
        { "type": "string", "description": "Direct task description" },
        { "$ref": "task_clarifier_output_schema.json", "description": "Clarified task from clarifier" }
      ]
    }
  }
}
```

---

## 11. Reference Architecture

### 11.1 Complete Dependency Graph

```
                                ┌─────────────────────────────────────────────┐
                                │         COMMON SCHEMAS (Level 0-2)          │
                                │                                             │
                                │  enums.json ◄──┬──────────────────────────┐ │
                                │       ▲        │                          │ │
                                │       │        │                          │ │
                                │  fields.json   │    metadata.json         │ │
                                │       ▲        │         ▲                │ │
                                │       │        │         │                │ │
                                │       ├────────┼─────────┤                │ │
                                │       │        │         │                │ │
                                │  decomposition_context.json               │ │
                                │       ▲        ▲                          │ │
                                │       │        │                          │ │
                                │  subtask.json  workflow.json              │ │
                                │       ▲              ▲                    │ │
                                │       │              │                    │ │
                                │  orchestration.json  │                    │ │
                                │       ▲              │                    │ │
                                │       │              │                    │ │
                                │  data_contract.json  │                    │ │
                                │       ▲              │                    │ │
                                │       │              │                    │ │
                                │  method_recommendation.json               │ │
                                │       ▲                                   │ │
                                └───────┼───────────────────────────────────┘
                                        │
┌───────────────────────────────────────┼───────────────────────────────────────┐
│                      COMPONENT SCHEMAS (Level 3-4)                            │
│                                       │                                       │
│  ┌──────────────────┐                 │                                       │
│  │ task_clarifier   │─────references──┼──▶ common/*                           │
│  │ input/output     │                 │                                       │
│  └────────┬─────────┘                 │                                       │
│           │output                     │                                       │
│           ▼                           │                                       │
│  ┌──────────────────┐                 │                                       │
│  │ task_decomposer  │─────references──┼──▶ common/*                           │
│  │ input/output     │                 │                                       │
│  └────────┬─────────┘                 │                                       │
│           │output                     │                                       │
│           ▼                           │                                       │
│  ┌─────────────────────────┐          │                                       │
│  │ data_contract_designer  │──refs────┼──▶ common/*, task_decomposer_output   │
│  │ input/output            │          │                                       │
│  └────────┬────────────────┘          │                                       │
│           │output                     │                                       │
│           ▼                           │                                       │
│  ┌──────────────────┐                 │                                       │
│  │ method_recommender│──refs──────────┼──▶ common/*, upstream outputs         │
│  │ input/output     │                 │                                       │
│  └────────┬─────────┘                 │                                       │
│           │output                     │                                       │
│           ▼                           │                                       │
│  ┌──────────────────┐                 │                                       │
│  │ prompt_builder   │──refs───────────┼──▶ common/*, upstream outputs         │
│  │ input/output     │                 │                                       │
│  └────────┬─────────┘                 │                                       │
│           │output                     │                                       │
│           ▼                           │                                       │
│  ┌──────────────────┐                 │                                       │
│  │ model_recommender│──refs───────────┼──▶ common/*, upstream outputs         │
│  │ input/output     │                 │                                       │
│  └────────┬─────────┘                 │                                       │
│           │output                     │                                       │
│           ▼                           │                                       │
│  ┌─────────────────────────┐          │                                       │
│  │ workflow_definition     │──refs────┼──▶ common/*, ALL component outputs    │
│  │ (Level 4)               │          │                                       │
│  └─────────────────────────┘          │                                       │
│                                       │                                       │
└───────────────────────────────────────┴───────────────────────────────────────┘
```

---

## 12. Appendix

### 12.1 Quick Reference Card

```
╔═══════════════════════════════════════════════════════════════════════════════╗
║                    SCHEMA DESIGN QUICK REFERENCE                              ║
╠═══════════════════════════════════════════════════════════════════════════════╣
║                                                                               ║
║  RULE 1: References flow DOWNWARD only                                        ║
║  RULE 2: Never redefine - always reference or extend with allOf               ║
║  RULE 3: Common schemas are shared; component schemas follow pipeline         ║
║  RULE 4: Enums belong in enums.json, atomic fields in fields.json             ║
║  RULE 5: Each component adds information, doesn't duplicate                   ║
║                                                                               ║
║  PIPELINE ORDER:                                                              ║
║    clarifier → decomposer → contract → method → prompt → model → workflow     ║
║                                                                               ║
║  COMMON SCHEMA HIERARCHY:                                                     ║
║    L0: enums, fields, metadata (foundations)                                  ║
║    L1: confidence, data_contract, method_recommendation (primitives)          ║
║    L2: orchestration, subtask, workflow (composites)                          ║
║                                                                               ║
║  PROHIBITED:                                                                  ║
║    ✗ Downstream component referencing upstream component                      ║
║    ✗ Component schema referencing workflow_definition                         ║
║    ✗ Common schema referencing component schema                               ║
║    ✗ Redefining fields that exist in common schemas                           ║
║                                                                               ║
╚═══════════════════════════════════════════════════════════════════════════════╝
```

### 12.2 Version History

| Version | Date | Changes |
|---------|------|---------|
| 1.2.0 | 2024-12-31 | Completed §10.2 migration: refactored task_decomposer to focus on decomposition only; workflow context moved to data_contract_designer via `enriched_subtasks` |
| 1.1.0 | 2024-12-31 | Completed §10.1 migration: resolved bidirectional schema references via `decomposition_context.json` |
| 1.0.0 | 2024-12-31 | Initial schema design guide |

---

*This document is the authoritative source for schema architecture decisions in the Agent Framework.*
