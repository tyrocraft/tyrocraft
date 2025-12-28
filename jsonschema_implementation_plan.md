# JSON Schema Implementation Plan

**Project:** agent-framework
**Created:** 2024-12-28
**Priority:** Critical fixes first, then optimizations

---

## Overview

This plan addresses the issues identified in `jsonschema_review_report.md` with prioritized, actionable changes.

---

## Phase 1: Critical Fixes (Immediate)

### 1.1 Remove Duplicate Schemas from agent-builder/

**Priority:** CRITICAL
**Risk:** Low (schemas are duplicates or subsets)
**Effort:** Medium

**Actions:**

1. **Verify no code references agent-builder/ schemas directly**
   ```bash
   grep -r "agent-builder.*schema" --include="*.py" --include="*.ts" .
   ```

2. **Delete duplicate schema directories**
   ```
   DELETE: agent-builder/data-contract-designer/
   DELETE: agent-builder/method-recommender/
   DELETE: agent-builder/model-metadata-curator/
   DELETE: agent-builder/model-recommender/
   DELETE: agent-builder/output-transformer/
   DELETE: agent-builder/prompt-builders/
   DELETE: agent-builder/task-clarifier/
   DELETE: agent-builder/task-decomposer/
   ```

3. **Keep agent-builder/ for prompts and other non-schema files**
   - Review each directory for non-schema content first
   - Only delete JSON schema files

**Validation:**
- Run existing test suite
- Verify SchemaManager can load all schemas

### 1.2 Standardize Schema Naming

**Priority:** HIGH
**Risk:** Low
**Effort:** Low

**Actions:**

1. **Rename schemas to consistent pattern:**
   ```
   task_decomposer_input.json  → task_decomposer_input_schema.json
   task_decomposer_output.json → task_decomposer_output_schema.json
   ```

2. **Update all $ref paths to new names**

3. **Update SchemaManager and component code**

**Files to Rename:**
| Current | New |
|---------|-----|
| `task_decomposer_input.json` | `task_decomposer_input_schema.json` |
| `task_decomposer_output.json` | `task_decomposer_output_schema.json` |

---

## Phase 2: Token Optimization (Short-term)

### 2.1 Migrate Remaining Inline Definitions to $refs

**Priority:** HIGH (for LLM token efficiency)
**Risk:** Medium (requires validation)
**Effort:** Medium

**Affected Schemas:**

#### 2.1.1 transformer_input_schema.json

**Current Issue:** Some inline definitions
**Fix:** Add $refs to common schemas

```json
// Before
"complexity_level": {
  "type": "string",
  "enum": ["low", "medium", "high"]
}

// After
"complexity_level": {
  "$ref": "common/enums.json#/$defs/complexity_level"
}
```

### 2.2 Add Missing Common Schema References

**Priority:** MEDIUM
**Effort:** Low

**Patterns to Extract:**

1. **confidence_score usage**
   ```json
   // Replace this pattern wherever it appears:
   "confidence": {
     "type": "number",
     "minimum": 0.0,
     "maximum": 1.0
   }

   // With:
   "confidence": {
     "$ref": "common/enums.json#/$defs/confidence_score"
   }
   ```

2. **timestamp usage**
   ```json
   // Replace:
   "timestamp": {
     "type": "string",
     "format": "date-time"
   }

   // With:
   "timestamp": {
     "$ref": "common/metadata.json#/$defs/timestamp"
   }
   ```

---

## Phase 3: Documentation & Testing (Medium-term)

### 3.1 Update Common Schema README

**Priority:** MEDIUM
**Effort:** Low

**Actions:**
1. Add version history entry for cleanup
2. Document removed duplicates
3. Update schema reference map table

### 3.2 Add Integration Tests for Schema Resolution

**Priority:** MEDIUM
**Effort:** Medium

**New Test Cases:**

```python
class TestSchemaResolutionIntegration:
    """Verify all schemas can be loaded and resolved."""

    def test_all_schemas_load(self, real_schema_manager):
        """Every schema file should load without errors."""
        schema_files = glob.glob("agent_framework/schemas/*.json")
        for schema_file in schema_files:
            name = os.path.basename(schema_file).replace('.json', '')
            schema = real_schema_manager.get_resolved_schema(name)
            assert schema is not None

    def test_no_unresolved_refs(self, real_schema_manager):
        """Resolved schemas should have no $ref keys."""
        schema = real_schema_manager.get_resolved_schema("task_decomposer_output")
        assert "$ref" not in json.dumps(schema)

    def test_token_count_reasonable(self, real_schema_manager):
        """Resolved schemas should be token-efficient."""
        schema = real_schema_manager.get_resolved_schema("universal_prompt_builder_input_schema")
        json_str = json.dumps(schema)
        # Rough token estimate: ~4 chars per token
        estimated_tokens = len(json_str) / 4
        assert estimated_tokens < 10000, f"Schema too large: {estimated_tokens} tokens"
```

### 3.3 Add Schema Validation CI Check

**Priority:** LOW
**Effort:** Low

**Add to CI pipeline:**
```yaml
- name: Validate Schemas
  run: |
    python -c "
    from agent_framework.core.schema_manager import SchemaManager
    import glob

    manager = SchemaManager('./agent_framework/schemas')
    for schema_file in glob.glob('agent_framework/schemas/*.json'):
        name = schema_file.split('/')[-1].replace('.json', '')
        if not name.startswith('common/'):
            manager.get_resolved_schema(name)
    print('All schemas validated successfully')
    "
```

---

## Phase 4: Optional Enhancements

### 4.1 Schema Registry Implementation

**Priority:** LOW (enhancement)
**Effort:** High

**Proposed Implementation:**

```python
# agent_framework/core/schema_registry.py

from dataclasses import dataclass
from typing import Dict, Optional

@dataclass
class SchemaEntry:
    name: str
    file_path: str
    version: str
    description: str
    input_for: Optional[str] = None
    output_for: Optional[str] = None

SCHEMA_REGISTRY: Dict[str, SchemaEntry] = {
    "task_decomposer.input": SchemaEntry(
        name="TaskDecomposerInput",
        file_path="task_decomposer_input_schema.json",
        version="1.0.0",
        description="Input schema for task decomposition component",
        input_for="TaskDecomposer"
    ),
    # ... more entries
}
```

**Benefits:**
- Explicit versioning
- Component-schema mapping
- Self-documenting

### 4.2 Schema Auto-documentation

**Priority:** LOW
**Effort:** Medium

**Generate schema documentation from JSON Schema:**
```python
def generate_schema_docs(schema_name: str) -> str:
    """Generate markdown documentation from schema."""
    schema = manager.get_resolved_schema(schema_name)
    return render_schema_to_markdown(schema)
```

---

## Implementation Checklist

### Phase 1: Critical Fixes
- [ ] Audit code for agent-builder/ schema references
- [ ] Delete duplicate schemas from agent-builder/
- [ ] Rename task_decomposer schemas to consistent naming
- [ ] Update all internal $ref paths
- [ ] Run full test suite
- [ ] Commit with clear message

### Phase 2: Token Optimization
- [ ] Audit transformer_input_schema.json for inline defs
- [ ] Replace inline enums with $refs
- [ ] Replace inline confidence patterns with $refs
- [ ] Replace inline timestamp patterns with $refs
- [ ] Measure token reduction

### Phase 3: Documentation & Testing
- [ ] Update common/README.md
- [ ] Add schema resolution integration tests
- [ ] Add token count validation test
- [ ] Add CI schema validation step

### Phase 4: Optional
- [ ] Design schema registry
- [ ] Implement schema registry
- [ ] Generate auto-documentation

---

## Rollback Plan

If issues arise after Phase 1:

1. **Restore deleted files from git:**
   ```bash
   git checkout HEAD~1 -- agent-builder/
   ```

2. **Revert schema renames:**
   ```bash
   git checkout HEAD~1 -- agent_framework/schemas/
   ```

3. **Key validation before proceeding:**
   - All tests pass
   - Schema resolution works
   - No import errors in Python code

---

## Success Criteria

| Metric | Current | Target | Verification |
|--------|---------|--------|--------------|
| Duplicate schemas | 12 | 0 | `find . -name "*.json" \| sort \| uniq -d` |
| Inline enum defs | 8+ | 0 | Manual review |
| Test coverage | ~85% | >90% | pytest --cov |
| Schema load time | N/A | <100ms | Performance test |
| Token efficiency | 60% waste | <5% waste | Token count test |

---

## Timeline Estimates

| Phase | Effort | Dependencies |
|-------|--------|--------------|
| Phase 1.1 (Remove duplicates) | 1-2 hours | None |
| Phase 1.2 (Naming) | 30 min | Phase 1.1 |
| Phase 2.1-2.2 (Token optimization) | 2-3 hours | Phase 1 |
| Phase 3.1 (Docs) | 30 min | Phase 2 |
| Phase 3.2 (Tests) | 1-2 hours | Phase 2 |
| Phase 3.3 (CI) | 30 min | Phase 3.2 |
| Phase 4 (Optional) | 4-8 hours | All above |

---

## Notes

- All changes should be made in a feature branch
- Run tests after each phase
- Document any breaking changes
- Consider semantic versioning for schema changes
