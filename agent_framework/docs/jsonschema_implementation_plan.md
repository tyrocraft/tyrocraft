# JSON Schema Implementation Plan

## Overview

This document outlines the prioritized implementation plan for addressing issues identified in the JSON Schema Review Report. Changes are organized into phases with clear dependencies and estimated effort.

---

## Phase 1: Critical Fixes (Immediate)

### 1.1 Fix Root-Level $ref with Ignored Siblings

**Priority:** P0 - Critical
**Effort:** Low (1-2 hours)
**Dependencies:** None

**Files to Modify:**
1. `chain_of_thought_prompt_builder_input_schema.json`
2. `create_prompt_builder_input_schema.json`
3. `few_shot_prompt_builder_input_schema.json`
4. `react_prompt_builder_input_schema.json`
5. `rice_prompt_builder_input_schema.json`
6. `rtf_prompt_builder_input_schema.json`
7. `zero_shot_prompt_builder_input_schema.json`

**Change Pattern:**

Before:
```json
{
  "$schema": "http://json-schema.org/draft-07/schema#",
  "$ref": "universal_prompt_builder_input_schema.json",
  "title": "Chain-of-Thought Prompt Builder Input Schema",
  "description": "..."
}
```

After:
```json
{
  "$schema": "http://json-schema.org/draft-07/schema#",
  "title": "Chain-of-Thought Prompt Builder Input Schema",
  "description": "Input schema for the Chain-of-Thought prompt builder. Extends the universal prompt builder input schema.",
  "allOf": [
    { "$ref": "universal_prompt_builder_input_schema.json" }
  ]
}
```

**Validation Steps:**
1. Run existing tests to ensure no regression
2. Manually validate with a sample data object
3. Verify SchemaManager resolves correctly

---

## Phase 2: High Priority Improvements

### 2.1 Consolidate Inline Enums to Use $ref

**Priority:** P1 - High
**Effort:** Medium (2-3 hours)
**Dependencies:** Phase 1 complete

**Files to Modify:**
1. `task_decomposer_output.json`
2. `prompt_method_recommender_schema.json`

**Changes:**

For `task_decomposer_output.json`:

Before:
```json
"identified_operations": {
  "type": "array",
  "items": {
    "type": "string",
    "enum": [
      "extraction", "generation", "transformation",
      "analysis", "classification", "decision",
      "research", "creative", "conversation"
    ]
  }
}
```

After:
```json
"identified_operations": {
  "type": "array",
  "items": {
    "$ref": "common/enums.json#/$defs/task_category"
  }
}
```

Also update `operation_type` in subtask definitions:
```json
"operation_type": {
  "$ref": "common/enums.json#/$defs/task_category"
}
```

And `estimated_complexity`:
```json
"estimated_complexity": {
  "$ref": "common/enums.json#/$defs/complexity_level"
}
```

Note: The inline `estimated_complexity` enum uses `["simple", "moderate", "complex"]` while `common/enums.json` uses `["low", "medium", "high"]`. Decision needed:
- Option A: Update inline to use common enum (may require data migration)
- Option B: Add new enum to common/enums.json for complexity variants

**Recommendation:** Add `task_complexity` enum to `common/enums.json`:
```json
"task_complexity": {
  "type": "string",
  "enum": ["simple", "moderate", "complex"],
  "description": "Task-specific complexity level"
}
```

### 2.2 Address Duplicate Schemas in agent-builder/

**Priority:** P1 - High
**Effort:** Medium (1-2 hours)
**Dependencies:** None

**Approach:** Remove duplicate schemas and update any references

**Steps:**
1. Verify `agent-builder/` schemas are not actively used
2. Search codebase for references to `agent-builder/` paths
3. If unused: Delete the directory
4. If used: Either symlink or update references to `agent_framework/schemas/`

**Files to Remove (if unused):**
```
agent-builder/
├── data-contract-designer/
│   ├── data_contract_designer_input_schema.json
│   └── data_contract_designer_output_schema.json
├── method-recommender/
│   └── prompt_method_recommender_schema.json
├── model-metadata-curator/
│   ├── model_metadata_curator_input_schema.json
│   └── model_metadata_curator_output_schema.json
├── model-recommender/
│   ├── model_recommender_input_schema.json
│   └── model_recommender_output_schema.json
├── output-transformer/
│   └── transformer_input_schema.json
├── prompt-builders/
│   ├── chain_of_thought_output_schema.json
│   ├── create_output_schema.json
│   ├── few_shot_output_schema.json
│   ├── react_output_schema.json
│   ├── rice_output_schema.json
│   ├── rtf_output_schema.json
│   ├── universal_prompt_builder_input_schema.json
│   └── zero_shot_output_schema.json
├── task-clarifier/
│   └── task_clarifier_schema.json
└── task-decomposer/
    └── task_decomposer_schema.json
```

---

## Phase 3: Medium Priority Improvements

### 3.1 Standardize Version Patterns

**Priority:** P2 - Medium
**Effort:** Low (1 hour)
**Dependencies:** None

**Files to Modify:**
1. `task_decomposer_output.json`
2. Any other schemas with version fields

**Changes:**

Update `task_decomposer_output.json`:
```json
// Before
"decomposer_version": {
  "type": "string",
  "pattern": "^v[0-9]+\\.[0-9]+$"
}

// After
"decomposer_version": {
  "$ref": "common/metadata.json#/$defs/semantic_version_strict"
}
```

Or if 'v' prefix is required, add to metadata.json:
```json
"semantic_version_v_prefix": {
  "type": "string",
  "pattern": "^v\\d+\\.\\d+\\.\\d+$",
  "description": "Semantic version with 'v' prefix (e.g., v1.0.0)"
}
```

### 3.2 Add additionalProperties Consistently

**Priority:** P2 - Medium
**Effort:** Medium (2-3 hours)
**Dependencies:** None

**Files to Modify:**
- All schemas with object types that should be strict

**Strategy:**
1. Add `"additionalProperties": false` to objects that define complete contracts
2. Add `"additionalProperties": true` (or omit) for extensible objects
3. Document the decision for each schema

**Example Changes:**

`task_decomposer_output.json`:
```json
"decomposition_analysis": {
  "type": "object",
  "required": [...],
  "properties": {...},
  "additionalProperties": false  // ADD
}
```

### 3.3 Add Required Fields to Incomplete Objects

**Priority:** P2 - Medium
**Effort:** Medium (2 hours)
**Dependencies:** None

**Files to Modify:**
1. `common/orchestration.json` - validation_rule
2. `common/subtask.json` - error_condition, expected_duration
3. Other incomplete object definitions

**Example:**

`common/orchestration.json`:
```json
"validation_rule": {
  "type": "object",
  "required": ["field", "rule"],  // ADD
  "properties": {...}
}
```

---

## Phase 4: Low Priority Enhancements

### 4.1 Add Missing Descriptions

**Priority:** P3 - Low
**Effort:** Low (1-2 hours)
**Dependencies:** None

Review all schemas and add descriptions where missing.

### 4.2 Create Schema Documentation Generator

**Priority:** P3 - Low
**Effort:** High (4-6 hours)
**Dependencies:** All other phases complete

Create a script to generate documentation from schemas:
- Extract titles, descriptions
- Generate markdown documentation
- Include examples from schemas

---

## Implementation Checklist

### Phase 1 Checklist
- [ ] Update chain_of_thought_prompt_builder_input_schema.json
- [ ] Update create_prompt_builder_input_schema.json
- [ ] Update few_shot_prompt_builder_input_schema.json
- [ ] Update react_prompt_builder_input_schema.json
- [ ] Update rice_prompt_builder_input_schema.json
- [ ] Update rtf_prompt_builder_input_schema.json
- [ ] Update zero_shot_prompt_builder_input_schema.json
- [ ] Run test suite
- [ ] Verify schema resolution works correctly

### Phase 2 Checklist
- [ ] Add task_complexity enum to common/enums.json
- [ ] Update task_decomposer_output.json to use $ref
- [ ] Update prompt_method_recommender_schema.json to use $ref
- [ ] Verify agent-builder/ schemas usage
- [ ] Remove or consolidate agent-builder/ schemas
- [ ] Run test suite

### Phase 3 Checklist
- [ ] Standardize version patterns
- [ ] Add additionalProperties to all object schemas
- [ ] Add required fields to incomplete objects
- [ ] Run test suite

### Phase 4 Checklist
- [ ] Add missing descriptions
- [ ] Update tests for new schema requirements
- [ ] Create documentation generator (optional)

---

## Testing Strategy

### Unit Tests to Add

1. **Schema Resolution Tests:**
   - Test that allOf with $ref resolves correctly
   - Verify title/description are preserved after resolution

2. **Enum Consistency Tests:**
   - Validate inline enums match common definitions
   - Test boundary values for all enums

3. **Validation Tests:**
   - Test additionalProperties rejection
   - Test required field enforcement
   - Test version pattern matching

### Integration Tests

1. **Component Validation:**
   - Test each component with valid input
   - Test each component with invalid input
   - Verify error messages are helpful

2. **End-to-End:**
   - Test full workflow from task decomposition to prompt building
   - Verify data flows correctly between components

---

## Rollback Plan

If issues arise after deployment:

1. **Immediate Rollback:**
   - Git revert the schema changes
   - Clear SchemaManager caches
   - Restart services

2. **Partial Rollback:**
   - Identify specific problematic schema
   - Revert only that file
   - Update tests to prevent regression

---

## Success Criteria

The implementation is successful when:

- [ ] All 7 prompt builder input schemas use correct allOf pattern
- [ ] All inline enums reference common definitions
- [ ] No duplicate schemas exist in agent-builder/
- [ ] All tests pass (existing + new)
- [ ] Schema validation works correctly for all components
- [ ] Documentation is updated

---

## Notes for Implementation

1. **Make changes incrementally** - Commit after each file change
2. **Run tests frequently** - After each change
3. **Keep schemas valid** - Always validate with jsonschema before committing
4. **Preserve backward compatibility** - Don't change field names or required fields without migration plan
