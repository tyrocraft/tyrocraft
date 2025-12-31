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
| `data_contract.json` | `enums.json`, `fields.json` |
| `method_recommendation.json` | `enums.json`, `orchestration.json` |
| `orchestration.json` | `enums.json`, `metadata.json` |
| `subtask.json` | `enums.json`, `fields.json` |
| `workflow.json` | `enums.json`, `fields.json`, `orchestration.json` |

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
| `data_contract.json` | Input/output contract structures |
| `method_recommendation.json` | Method selection patterns |
| `orchestration.json` | Model requirements and execution config |
| `subtask.json` | Subtask specification patterns |
| `workflow.json` | Workflow primitive structures |

### 5.3 Stability Layers

Lower levels change less frequently than higher levels:

```
MOST STABLE    ▲  enums.json, fields.json
               │  metadata.json, confidence.json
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
| Common schemas use only allowed references | ⚠️ PARTIAL | `subtask.json` references `workflow.json` and vice versa |
| Component schemas follow pipeline flow | ⚠️ PARTIAL | `task_decomposer` outputs workflow orchestration hints |
| No circular dependencies | ⚠️ RISK | Bidirectional reference between subtask.json and workflow.json |
| All enums in enums.json | ✅ COMPLIANT | |
| All atomic fields in fields.json | ✅ COMPLIANT | |
| task_clarifier exists | ❌ MISSING | Not yet implemented |

### 9.2 Identified Issues

#### Issue 1: Bidirectional Common Schema Reference

**Problem**: `subtask.json` and `workflow.json` reference each other.

```
subtask.json ──references──▶ workflow.json#/$defs/execution_dependencies
subtask.json ──references──▶ workflow.json#/$defs/position_in_workflow
workflow.json ──references──▶ subtask.json#/$defs/subtask_specification
```

**Impact**: Creates implicit coupling and potential resolution issues.

**Resolution**: See Migration Path §10.1

#### Issue 2: Task Decomposer Outputs Workflow Context

**Problem**: `task_decomposer_output_schema.json` includes workflow-specific structures:
- `position_in_workflow`
- `data_flow_dependencies`
- `inherited_constraints`
- `orchestration_hints`

**Impact**: Task decomposer is doing more than decomposition; it's pre-populating workflow orchestration data that should be added downstream.

**Resolution**: See Migration Path §10.2

#### Issue 3: Missing Task Clarifier

**Problem**: `task_clarifier` component is not implemented but is part of the canonical flow.

**Impact**: User inputs go directly to task_decomposer without clarification step.

**Resolution**: See Migration Path §10.3

---

## 10. Migration Path

### 10.1 Resolve Bidirectional Common Schema References

**Phase 1: Extract Shared Primitives**

Create a new `common/decomposition_context.json` for structures used by both subtask and workflow:

```json
// common/decomposition_context.json
{
  "$schema": "http://json-schema.org/draft-07/schema#",
  "title": "Decomposition Context Primitives",
  "$defs": {
    "execution_dependencies": {
      "type": "array",
      "description": "IDs of subtasks this depends on",
      "items": {
        "type": "string",
        "pattern": "^(task|subtask)_[0-9]+$"
      },
      "default": []
    },
    "position_in_workflow": {
      "type": "object",
      "required": ["step_number", "total_steps", "is_final_step"],
      "properties": {
        "step_number": { "type": "integer", "minimum": 1 },
        "total_steps": { "type": "integer", "minimum": 1 },
        "is_final_step": { "type": "boolean" }
      }
    },
    "data_flow_dependencies": {
      "type": "object",
      "required": ["input_from", "output_to"],
      "properties": {
        "input_from": { "type": "string" },
        "expected_input_format": { "type": "string" },
        "output_to": { "type": "string" },
        "required_output_format": { "type": "string" }
      }
    },
    "orchestration_hints": {
      "type": "object",
      "properties": {
        "can_fail_gracefully": { "type": "boolean" },
        "critical_for_success": { "type": "boolean" },
        "parallel_candidate": { "type": "boolean" }
      }
    },
    "inherited_constraints": {
      "type": "object",
      "properties": {
        "domain": { "type": ["string", "null"] },
        "tone": { "type": ["string", "null"] },
        "audience": { "type": ["string", "null"] },
        "token_budget": { "type": ["string", "null"] },
        "error_tolerance": { "type": ["string", "null"] },
        "other_constraints": { "type": "array", "items": { "type": "string" } }
      }
    }
  }
}
```

**Phase 2: Update References**

Update `subtask.json` to reference `decomposition_context.json`:
```json
// Before
{ "$ref": "workflow.json#/$defs/execution_dependencies" }

// After
{ "$ref": "decomposition_context.json#/$defs/execution_dependencies" }
```

Update `workflow.json` to reference `decomposition_context.json`:
```json
// Before (inline definitions)
"execution_dependencies": { ... }

// After
"execution_dependencies": { "$ref": "decomposition_context.json#/$defs/execution_dependencies" }
```

**Phase 3: Remove Bidirectional References**

After migration:
- `subtask.json` references: `fields.json`, `enums.json`, `decomposition_context.json`
- `workflow.json` references: `fields.json`, `enums.json`, `orchestration.json`, `decomposition_context.json`
- No bidirectional references remain

### 10.2 Refactor Task Decomposer Output

**Current State**: Task decomposer outputs workflow orchestration information.

**Target State**: Task decomposer outputs only decomposition results; workflow context is added by data_contract_designer.

**Phase 1: Define Clean Decomposer Output**

```json
// task_decomposer_output_schema.json (refactored)
{
  "properties": {
    "decomposition_analysis": {
      "type": "object",
      "properties": {
        "requires_decomposition": { "type": "boolean" },
        "complexity_score": { "type": "number", "minimum": 1, "maximum": 10 },
        "decomposition_reasoning": { "type": "array", "items": { "type": "string" } },
        "identified_operations": {
          "type": "array",
          "items": { "$ref": "common/enums.json#/$defs/operation_type" }
        }
      }
    },
    "execution_plan": {
      "type": "object",
      "properties": {
        "type": { "$ref": "common/enums.json#/$defs/execution_strategy" },
        "subtasks": {
          "type": "array",
          "items": { "$ref": "common/subtask.json#/$defs/subtask_decomposition" }
        }
      }
    },
    "dependency_graph": {
      "type": "object",
      "description": "Simple dependency information without workflow context",
      "properties": {
        "edges": {
          "type": "array",
          "items": {
            "type": "object",
            "properties": {
              "from": { "type": "string" },
              "to": { "type": "string" }
            }
          }
        },
        "parallel_groups": {
          "type": "array",
          "items": { "type": "array", "items": { "type": "string" } }
        }
      }
    },
    "metadata": {
      "type": "object",
      "properties": {
        "analysis_timestamp": { "$ref": "common/metadata.json#/$defs/timestamp" },
        "decomposer_version": { "$ref": "common/metadata.json#/$defs/semantic_version" }
      }
    }
  }
}
```

**Phase 2: Move Workflow Context to Data Contract Designer**

The data_contract_designer adds workflow context:

```json
// data_contract_designer_output_schema.json (enhanced)
{
  "properties": {
    "enriched_subtasks": {
      "type": "array",
      "items": {
        "allOf": [
          { "$ref": "common/subtask.json#/$defs/subtask_decomposition" },
          {
            "type": "object",
            "properties": {
              "position_in_workflow": {
                "$ref": "common/decomposition_context.json#/$defs/position_in_workflow"
              },
              "data_flow": {
                "$ref": "common/decomposition_context.json#/$defs/data_flow_dependencies"
              },
              "orchestration_hints": {
                "$ref": "common/decomposition_context.json#/$defs/orchestration_hints"
              },
              "input_contract": { "$ref": "common/data_contract.json#/$defs/input_contract" },
              "output_contract": { "$ref": "common/data_contract.json#/$defs/output_contract" }
            }
          }
        ]
      }
    }
  }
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
| 1.0.0 | 2024-12-31 | Initial schema design guide |

---

*This document is the authoritative source for schema architecture decisions in the Agent Framework.*
