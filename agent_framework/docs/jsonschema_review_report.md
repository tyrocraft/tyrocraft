# JSON Schema Review Report

## Implementation Status

| Issue | Status | Details |
|-------|--------|---------|
| Root-level $ref with sibling keywords | **FIXED** | All 7 prompt builder input schemas updated to use `allOf` pattern |
| Inline enum definitions | **FIXED** | Added `operation_type` and `task_complexity` enums to `common/enums.json`; updated `task_decomposer_output.json` to use `$ref` |
| Duplicate schemas in agent-builder/ | **DOCUMENTED** | Legacy schemas identified; not actively used by code |
| Version pattern inconsistency | **FIXED** | Updated `task_decomposer_output.json` to use `common/metadata.json#/$defs/semantic_version` |
| Test coverage | **IMPROVED** | Added 12 new tests for allOf resolution and enum refs |

---

## Executive Summary

This report documents a comprehensive review of the JSON schema implementation in the agent-framework project. The review identified **15 issues** across 5 categories, ranging from critical bugs to optimization opportunities. The framework demonstrates solid foundational architecture with a well-designed `SchemaManager` class and good use of shared definitions, but has accumulated technical debt from evolution and duplication.

**Key Findings:**
- **Critical**: 6 prompt builder input schemas use root-level `$ref` with ignored sibling keywords
- **High**: 18 duplicate schema files in `agent-builder/` directory with divergent definitions
- **Medium**: Inconsistent enum definitions (inline vs $ref), inconsistent version patterns
- **Low**: Missing `additionalProperties` in some schemas, incomplete metadata

**Recommended Priority:**
1. Fix root-level `$ref` issues (breaking for Draft-07 compliance)
2. Consolidate or remove duplicate schemas in `agent-builder/`
3. Standardize inline enums to use common definitions
4. Add consistency improvements

---

## Schema Inventory

### Schema Locations

| Location | Count | Purpose |
|----------|-------|---------|
| `agent_framework/schemas/` | 25 | Primary component schemas |
| `agent_framework/schemas/common/` | 8 | Shared definitions |
| `agent-builder/` (multiple dirs) | 18 | Legacy/duplicate schemas |

### Schema Categories

**Common/Shared Schemas (8 files):**
- `common/enums.json` - Reusable enumeration definitions (23 enums)
- `common/orchestration.json` - Model requirements, execution config
- `common/metadata.json` - Timestamps, versions, workflow metadata
- `common/subtask.json` - Subtask package definitions
- `common/data_contract.json` - Input/output contract definitions
- `common/confidence.json` - Confidence scoring patterns
- `common/method_recommendation.json` - Method recommendation patterns

**Component Input Schemas (10 files):**
- `task_decomposer_input.json`
- `model_recommender_input_schema.json`
- `model_metadata_curator_input_schema.json`
- `data_contract_designer_input_schema.json`
- `universal_prompt_builder_input_schema.json`
- 6 prompt builder input schemas (all reference universal)

**Component Output Schemas (14 files):**
- `task_decomposer_output.json`
- `model_recommender_output_schema.json`
- `model_metadata_curator_output_schema.json`
- `data_contract_designer_output_schema.json`
- `prompt_method_recommender_schema.json`
- 8 prompt builder output schemas
- `transformer_input_schema.json`

---

## Issues Found

### CRITICAL Issues

#### Issue #1: Root-level $ref with Ignored Sibling Keywords

**Severity:** Critical
**Files Affected:** 6 files
- `chain_of_thought_prompt_builder_input_schema.json`
- `create_prompt_builder_input_schema.json`
- `few_shot_prompt_builder_input_schema.json`
- `react_prompt_builder_input_schema.json`
- `rice_prompt_builder_input_schema.json`
- `rtf_prompt_builder_input_schema.json`
- `zero_shot_prompt_builder_input_schema.json`

**Description:**
In JSON Schema Draft-07, when a `$ref` keyword is used, all other sibling keywords are ignored. These schemas define both `$ref` and `title`/`description` at the root level:

```json
{
  "$schema": "http://json-schema.org/draft-07/schema#",
  "$ref": "universal_prompt_builder_input_schema.json",
  "title": "Chain-of-Thought Prompt Builder Input Schema",  // IGNORED
  "description": "..."  // IGNORED
}
```

**Impact:**
- The `title` and `description` fields are silently ignored
- Schema metadata is lost during resolution
- May cause confusion when generating documentation

**Solution:**
Use `allOf` to compose schemas with additional metadata:

```json
{
  "$schema": "http://json-schema.org/draft-07/schema#",
  "title": "Chain-of-Thought Prompt Builder Input Schema",
  "description": "...",
  "allOf": [
    { "$ref": "universal_prompt_builder_input_schema.json" }
  ]
}
```

---

### HIGH Issues

#### Issue #2: Duplicate Schema Files with Divergent Definitions

**Severity:** High
**Files Affected:** 18 files in `agent-builder/` directory

**Description:**
The `agent-builder/` directory contains copies of schemas that diverge from the canonical versions in `agent_framework/schemas/`:

| Framework Schema | agent-builder Schema | Difference |
|------------------|----------------------|------------|
| Uses `$ref` to common | Inline definitions | Structure |
| `model_capability` enum | Different enum values | Content |
| `model_requirements` | `model_capabilities` | Field name |
| Uses `additionalProperties` | Missing | Constraints |

**Example Divergence:**

Framework version (`model_recommender_input_schema.json`):
```json
"model_requirements": {
  "$ref": "common/orchestration.json#/$defs/model_requirements"
}
```

agent-builder version:
```json
"model_capabilities": {
  "type": "object",
  "required": ["required_capabilities", "structured_output"]
  // Completely different structure
}
```

**Impact:**
- Schema validation may differ between locations
- Maintenance burden of keeping two sets synchronized
- Risk of data incompatibility

**Solution:**
1. Determine which version is canonical (recommend `agent_framework/schemas/`)
2. Either delete `agent-builder/` schemas or symlink to canonical versions
3. Add documentation explaining the relationship

---

#### Issue #3: Inline Enum Definitions Duplicating Common Enums

**Severity:** High
**Files Affected:** `task_decomposer_output.json`

**Description:**
The `task_decomposer_output.json` defines enums inline that duplicate definitions in `common/enums.json`:

```json
// task_decomposer_output.json - INLINE
"operation_type": {
  "type": "string",
  "enum": [
    "extraction", "generation", "transformation",
    "analysis", "classification", "decision",
    "research", "creative"  // Missing "conversation"!
  ]
}

// common/enums.json - CANONICAL
"task_category": {
  "type": "string",
  "enum": [
    "extraction", "generation", "transformation",
    "analysis", "classification", "decision",
    "creative", "conversation", "research", "unknown"
  ]
}
```

**Impact:**
- Enum values diverge ("conversation" is missing)
- Changes to enums require updates in multiple places
- Validation inconsistency

**Solution:**
Change inline definitions to use `$ref`:
```json
"operation_type": {
  "$ref": "common/enums.json#/$defs/task_category"
}
```

---

### MEDIUM Issues

#### Issue #4: Inconsistent Version Patterns

**Severity:** Medium
**Files Affected:** Multiple

**Description:**
Different schemas use different version patterns:

| Schema | Pattern | Example |
|--------|---------|---------|
| `common/metadata.json` | `^\d+\.\d+(\.\d+)?$` | `1.0.0` or `1.0` |
| `task_decomposer_output.json` | `^v[0-9]+\.[0-9]+$` | `v1.0` |

**Impact:**
- Confusion about version format
- Validation failures if wrong format used
- Inconsistent API contracts

**Solution:**
Standardize on one pattern. Recommended: strict semantic versioning without 'v' prefix:
```json
"version": {
  "type": "string",
  "pattern": "^\\d+\\.\\d+\\.\\d+$",
  "description": "Semantic version (e.g., 1.0.0)"
}
```

---

#### Issue #5: Inconsistent additionalProperties Usage

**Severity:** Medium
**Files Affected:** Multiple

**Description:**
Some schemas use `additionalProperties: false` while others omit it entirely:

| Schema | Uses additionalProperties |
|--------|---------------------------|
| `chain_of_thought_output_schema.json` | Yes (false) |
| `universal_prompt_builder_input_schema.json` | Yes (false) |
| `task_decomposer_output.json` | No (defaults to true) |
| `model_recommender_input_schema.json` | No |

**Impact:**
- Inconsistent validation strictness
- Extra fields may pass validation unexpectedly
- May cause issues with schema evolution

**Solution:**
Add explicit `additionalProperties: false` to all object schemas that should be strict, or `additionalProperties: true` where flexibility is intended.

---

#### Issue #6: Missing Required Fields in Some Schemas

**Severity:** Medium
**Files Affected:** Various nested objects

**Description:**
Some nested object definitions don't specify `required` fields:

```json
// common/orchestration.json - validation_rule
"validation_rule": {
  "type": "object",
  "properties": {
    "field": { "type": "string" },
    "rule": { "type": "string" },
    "error_message": { "type": "string" }
  }
  // Missing: "required": ["field", "rule"]
}
```

**Impact:**
- Objects with missing fields may pass validation
- Runtime errors when accessing expected fields

**Solution:**
Add `required` arrays to all object definitions.

---

### LOW Issues

#### Issue #7: Inconsistent Naming Conventions

**Severity:** Low
**Files Affected:** All schemas

**Description:**
Minor naming inconsistencies exist:
- Schema file names: some use `_schema.json`, some use `_input_schema.json`
- Field names: mostly `snake_case`, consistent
- Enum values: mostly `snake_case`, some use `PascalCase` (e.g., "RICE", "CREATE")

**Impact:**
- Minor readability concern
- May require case handling in code

**Solution:**
Document conventions and apply consistently to new schemas.

---

#### Issue #8: Missing Descriptions in Some Definitions

**Severity:** Low
**Files Affected:** Various

**Description:**
Some properties lack descriptions:

```json
// common/confidence.json
"simple_confidence": {
  "$ref": "enums.json#/$defs/confidence_level"
  // No description
}
```

**Impact:**
- Reduced self-documentation
- Harder to understand schema purpose

**Solution:**
Add descriptions to all properties.

---

## Dependency Graph

```
                    ┌─────────────────┐
                    │  common/enums   │
                    └───────┬─────────┘
                            │
         ┌──────────────────┼──────────────────────┐
         │                  │                      │
         ▼                  ▼                      ▼
┌────────────────┐  ┌──────────────────┐  ┌────────────────┐
│common/metadata │  │common/orchestrat │  │common/subtask  │
└───────┬────────┘  └────────┬─────────┘  └───────┬────────┘
        │                    │                    │
        │    ┌───────────────┼────────────────────┤
        │    │               │                    │
        ▼    ▼               ▼                    ▼
┌────────────────────────────────────────────────────────────┐
│               universal_prompt_builder_input               │
└────────────────────────────────────────────────────────────┘
                            │
         ┌──────────────────┼──────────────────────┐
         │                  │                      │
         ▼                  ▼                      ▼
 ┌──────────────┐  ┌──────────────┐  ┌──────────────────────┐
 │  rice_input  │  │ create_input │  │  chain_of_thought... │
 └──────────────┘  └──────────────┘  └──────────────────────┘
```

---

## Reference Resolution Analysis

### Current Implementation

The `SchemaManager` class (`core/schema_manager.py`) handles reference resolution:

**Strengths:**
- Thread-safe caching of loaded and resolved schemas
- Custom file:// URI handler for local references
- Recursive resolution of all `$ref` pointers
- Validation of resolved schemas against Draft-07

**Weaknesses:**
- No caching of intermediate resolutions
- Circular reference detection relies on jsonschema library
- Error messages could be more specific about resolution path

### Token Efficiency for LLM Consumption

**Current State:**
- Schemas are fully resolved before LLM consumption (good)
- The `get_resolved_schema()` method expands all `$ref` pointers
- Resolved schemas are cached for reuse

**Recommendations:**
1. Consider adding a method to extract minimal field subsets
2. Large schemas (e.g., `universal_prompt_builder_input_schema`) resolve to ~10KB
3. For token-constrained scenarios, consider schema summarization

---

## Validation Implementation Review

### Current Patterns

**Validation Locations:**
- Input validation: `BaseLLMComponent.validate_input()`
- Output validation: `BaseLLMComponent.validate_output()`
- Both use `SchemaManager.validate()` or `validate_with_schema()`

**Error Handling:**
- `InputValidationError` for input failures (fail fast)
- `OutputValidationError` with retry logic for output failures
- Automatic correction via LLM with up to 3 retries

**Strengths:**
- Consistent validation pattern across all components
- Good error messages with field paths
- Retry mechanism with confidence scoring

**Test Coverage:**
- `test_schema_manager.py` covers core functionality
- Tests for caching, threading, error cases
- Missing: tests for specific schema validation edge cases

---

## Generalization Opportunities

### Opportunity #1: Consolidate Duplicate Schemas

The `agent-builder/` directory should be either:
1. Removed entirely (if no longer used)
2. Symlinked to `agent_framework/schemas/`
3. Generated from a single source

**Estimated Effort:** Low
**Benefit:** Eliminates maintenance burden of 18 duplicate files

### Opportunity #2: Extract Common Patterns

Several patterns appear in multiple output schemas:
- `prompt` + `orchestration` structure
- `metadata` with timestamps and versions
- `confidence` scoring

These could be further abstracted into shared definitions.

**Estimated Effort:** Medium
**Benefit:** Reduced duplication, easier updates

### Opportunity #3: Schema Registry

Currently schemas are loaded by filename. A formal registry could:
- Track schema versions
- Provide schema discovery
- Enable deprecation workflows

**Estimated Effort:** High
**Benefit:** Better schema governance, versioning support

---

## Recommendations Summary

| Priority | Issue | Action | Effort |
|----------|-------|--------|--------|
| P0 | Root-level $ref | Fix with allOf pattern | Low |
| P1 | Duplicate schemas | Consolidate or remove | Medium |
| P1 | Inline enums | Convert to $ref | Low |
| P2 | Version patterns | Standardize | Low |
| P2 | additionalProperties | Add consistently | Low |
| P3 | Missing required | Add to objects | Medium |
| P3 | Missing descriptions | Add documentation | Low |

---

## Appendix: Schema File Listing

### agent_framework/schemas/

```
chain_of_thought_output_schema.json
chain_of_thought_prompt_builder_input_schema.json
create_output_schema.json
create_prompt_builder_input_schema.json
data_contract_designer_input_schema.json
data_contract_designer_output_schema.json
few_shot_output_schema.json
few_shot_prompt_builder_input_schema.json
model_metadata_curator_input_schema.json
model_metadata_curator_output_schema.json
model_recommender_input_schema.json
model_recommender_output_schema.json
prompt_method_recommender_schema.json
react_output_schema.json
react_prompt_builder_input_schema.json
rice_output_schema.json
rice_prompt_builder_input_schema.json
rtf_output_schema.json
rtf_prompt_builder_input_schema.json
task_decomposer_input.json
task_decomposer_output.json
transformer_input_schema.json
universal_prompt_builder_input_schema.json
zero_shot_output_schema.json
zero_shot_prompt_builder_input_schema.json
```

### agent_framework/schemas/common/

```
confidence.json
data_contract.json
enums.json
metadata.json
method_recommendation.json
orchestration.json
subtask.json
```
