# Schema Management Components

The schema management classes in `agent_framework/core` load, validate, compare and describe JSON schemas. All are exported from `agent_framework.core` except the utility functions in `agent_framework.core.schema_utils`. For the schema files themselves, see the [common schemas](../schemas/common/README.md) and the [Schema Design Guide](../../docs/SCHEMA_DESIGN_GUIDE.md).

## Components

### Core Classes

#### SchemaLoader (`schema_loader.py`)
Handles loading and resolving JSON schemas from disk.

**Responsibilities:**
- Loading JSON schema files (by name without `.json`, from `agent_framework/schemas` unless another directory is given)
- Resolving `$ref` pointers within schemas (relative to the referencing file; `SchemaReferenceError` if one can't be resolved) and merging object `allOf`
- Caching loaded and resolved schemas
- Thread-safe operations

Pass the directory as an absolute path (`SchemaLoader(Path("./schemas").resolve())`): with a relative path, `get_resolved_schema()` currently fails with `ValueError: relative path can't be expressed as a file URI`. The examples below use relative paths for brevity.

**Key Methods:**
- `load_schema(schema_name)` - Load raw schema from file
- `get_resolved_schema(schema_name)` - Get fully resolved schema with all $refs expanded
- `preload_schemas(schema_names)` - Preload multiple schemas for performance
- `clear_cache()` - Clear schema caches

#### SchemaValidator (`schema_validator.py`)
Provides schema validation and information extraction.

**Responsibilities:**
- Validating data against JSON schemas
- Extracting constraints (enums, min/max, patterns)
- Extracting required fields
- Extracting data types
- Providing human-readable validation error messages

**Key Methods:**
- `validate(data, schema)` - Validate data against schema
- `extract_constraints(schema)` - Extract validation constraints
- `extract_required_fields(schema)` - Extract required field paths
- `extract_data_types(schema)` - Extract field types
- `get_field_schema(schema, field_path)` - Get schema for specific field
- `is_field_optional(schema, field_path)` - Whether a field is optional

#### SchemaComparator (`schema_comparator.py`)
Compares schemas to identify relationships and transformations.

**Responsibilities:**
- Identifying fields present in both input and output schemas
- Finding fields that need to be derived from input to output
- Detecting schema structure similarities
- Supporting data transformation planning

**Key Methods:**
- `find_identical_fields(input_schema, output_schema)` - Find common fields
- `find_derived_fields(input_schema, output_schema)` - Find fields needing computation
- `find_field_type_changes(input_schema, output_schema)` - Detect type transformations
- `get_transformation_summary(input_schema, output_schema)` - Comprehensive transformation analysis
- `compare_required_fields(input_schema, output_schema)` - Compare required fields

#### SchemaGuidance (`schema_guidance.py`)
Turns a schema into text guidance for LLM prompts at three levels: `generate_simple_guide()`, `generate_enhanced_guide()` and `generate_full_guide()`. `AgentComponent` uses them for its first three attempts. See the [Infrastructure Guide](../../docs/INFRASTRUCTURE_GUIDE.md#schemaguidance).


### Utilities

#### Schema Utils (`schema_utils.py`)
Common utility functions used across schema management classes to eliminate code duplication.

**Utilities:**
- `build_field_path(prefix, field_name)` - Build dot-separated field paths
- `normalize_type(type_value)` - Normalize type values (handles lists)
- `get_field_schema_by_path(schema, field_path)` - Get schema for specific field path
- `extract_field_paths(schema)` - Extract all field paths from schema
- `traverse_schema_properties(schema, callback)` - Generic schema traversal with callback

**Usage Example:**
```python
from agent_framework.core.schema_utils import (
    build_field_path,
    normalize_type,
    extract_field_paths
)

# Build field path
path = build_field_path("user", "address")  # Returns "user.address"

# Normalize types
type_str = normalize_type(["string", "null"])  # Returns "string | null"

# Extract all field paths
schema = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "age": {"type": "number"}
    }
}
paths = extract_field_paths(schema)  # Returns {"name", "age"}
```

## Architecture

The schema management system follows a **separation of concerns** design:

1. **SchemaLoader** - File I/O and reference resolution
2. **SchemaValidator** - Validation and schema analysis
3. **SchemaComparator** - Cross-schema analysis
4. **schema_utils** - Shared utilities to avoid code duplication

This architecture eliminates code duplication while maintaining clear responsibilities for each component.

## Design Principles

### Zero Duplication
All common operations (field path building, type normalization, schema traversal) are centralized in `schema_utils.py`. This eliminates duplicate code across classes.

### Stateless Utilities
SchemaValidator and SchemaComparator are stateless and can be used as static utilities or instantiated as needed.

### Thread Safety
SchemaLoader provides thread-safe caching operations using locks.

### Performance
- Schema caching for fast repeated access
- Lazy loading with preload support
- Efficient recursive algorithms

## Usage Examples

### Basic Validation
```python
from agent_framework.core import SchemaLoader, SchemaValidator

loader = SchemaLoader("./schemas")
schema = loader.get_resolved_schema("task_decomposer_output_schema")
is_valid, errors = SchemaValidator.validate(data, schema)
```

### Schema Analysis
```python
from agent_framework.core import SchemaValidator

# Extract constraints
constraints = SchemaValidator.extract_constraints(schema)
# Returns: {'age': {'minimum': 0, 'maximum': 120}}

# Extract required fields
required = SchemaValidator.extract_required_fields(schema)
# Returns: {'name', 'age', 'address.street'}
```

### Schema Comparison
```python
from agent_framework.core import SchemaComparator

# Find transformation requirements
summary = SchemaComparator.get_transformation_summary(
    input_schema,
    output_schema
)
# Returns: {
#     'passthrough_fields': ['task_id'],
#     'derived_fields': {'analysis': {...}},
#     'type_changes': {'timestamp': ('string', 'number')},
#     'input_only_fields': ['user_context'],
#     'output_only_fields': ['confidence']
# }
```

### Using Utilities Directly
```python
from agent_framework.core.schema_utils import traverse_schema_properties

def print_field_info(field_path, field_schema):
    print(f"{field_path}: {field_schema.get('type')}")

traverse_schema_properties(schema, print_field_info)
```

## Testing

Comprehensive test suites ensure correctness:
- `test_schema_loader.py` - Loader functionality
- `test_schema_validator.py` - Validation and extraction
- `test_schema_comparator.py` - Schema comparison
- `test_schema_guidance.py` - Schema guidance
- `test_schema_resolver.py` - Schema and prompt sources in workflows
- `test_schema_utils.py` - Utility functions

Run tests:
```bash
pytest agent_framework/tests/test_schema_*.py -v
```
