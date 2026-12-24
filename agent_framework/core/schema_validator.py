"""SchemaValidator: validation, and extraction of constraints, required fields and types.

This module provides schema validation and constraint extraction functionality.
"""

import copy
import hashlib
import json
import math
from typing import Any, Dict, List, Optional, Set, Tuple

from jsonschema import Draft7Validator

from .schema_utils import (
    build_field_path,
    get_field_schema_by_path,
    normalize_type,
    traverse_schema_properties,
)

#: Hashes of schemas found valid: the same ones are checked for every node and run
_valid_schemas: Dict[bytes, None] = {}
_MAX_VALID_SCHEMAS = 4096


def check_schema(schema: Any) -> None:
    """``Draft7Validator.check_schema``, once per content of a valid schema.

    Raises:
        SchemaError: If it is not a valid JSON Schema
    """
    # repr, unlike JSON, tells apart what the check does (a tuple from a list, 1 from "1")
    key = hashlib.sha256(repr(schema).encode("utf-8", "surrogatepass")).digest()
    if key in _valid_schemas:
        return
    Draft7Validator.check_schema(schema)
    if len(_valid_schemas) >= _MAX_VALID_SCHEMAS:
        _valid_schemas.clear()
    _valid_schemas[key] = None


def _coerce(data: Any, validator: Any) -> Any:
    """See SchemaValidator.coerce_types; changes ``data`` in place where it can."""
    for error in list(validator.iter_errors(data)):
        path = list(error.absolute_path)
        parent, value = None, data
        for key in path:
            parent, value = value, value[key]
        if error.validator == "type":
            new = _parse(value, error.validator_value)
        elif error.validator in ("anyOf", "oneOf"):
            whole = validator.evolve(schema={error.validator: error.validator_value})
            branches = (validator.evolve(schema=branch) for branch in error.validator_value)
            candidates = (_coerce(copy.deepcopy(value), branch) for branch in branches)
            new = next((c for c in candidates if whole.is_valid(c)), value)
        else:
            continue
        if parent is None:
            data = new
        else:
            parent[path[-1]] = new
    return data


def _parse(value: Any, types: Any) -> Any:
    """A string as the integer, number or boolean of ``types`` it stands for, else the value."""
    if not isinstance(value, str):
        return value
    try:
        parsed = json.loads(value)
    except (ValueError, RecursionError):
        return value
    types = [types] if isinstance(types, str) else types
    if isinstance(parsed, bool):
        fits = "boolean" in types
    elif isinstance(parsed, int):
        fits = "integer" in types or "number" in types
    else:
        fits = isinstance(parsed, float) and math.isfinite(parsed) and "number" in types
    return parsed if fits else value


class SchemaValidator:
    """Validates data against JSON schemas and extracts schema information.

    This class is responsible for:
    - Validating data against JSON schemas
    - Extracting constraints (enums, min/max, patterns) from schemas
    - Extracting required fields from schemas
    - Extracting data types from schemas
    - Providing human-readable validation error messages

    The SchemaValidator is stateless and can be used as a static utility.

    Example:
        >>> validator = SchemaValidator()
        >>> is_valid, errors = validator.validate(data, schema)
        >>> constraints = validator.extract_constraints(schema)
        >>> required = validator.extract_required_fields(schema)
    """

    @staticmethod
    def validate(data: Dict[str, Any], schema: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Validate data against a provided schema object.

        Args:
            data: Data to validate (must be a dictionary)
            schema: Schema dictionary to validate against

        Returns:
            Tuple of (is_valid, error_messages):
                - is_valid: True if data is valid, False otherwise
                - error_messages: List of human-readable error messages
                  (empty if valid)

        Example:
            >>> is_valid, errors = SchemaValidator.validate(data, schema)
            >>> if not is_valid:
            ...     for error in errors:
            ...         print(f"  - {error}")
        """
        validator = Draft7Validator(schema)
        errors = []

        for error in sorted(validator.iter_errors(data), key=str):
            # Create human-readable error message
            path = ".".join(str(p) for p in error.absolute_path) if error.absolute_path else "root"
            message = f"At '{path}': {error.message}"

            # Add schema path context if available
            if error.schema_path:
                schema_path = ".".join(str(p) for p in error.schema_path)
                message += f" (schema path: {schema_path})"

            errors.append(message)

        is_valid = len(errors) == 0
        return is_valid, errors

    @staticmethod
    def coerce_types(data: Any, schema: Dict[str, Any]) -> Any:
        """A copy of the data in which strings have the type the schema asks for.

        Only a string that the schema refuses for its type changes, to the
        integer, number or boolean it is in JSON notation (``"5"``, ``"0.5"``,
        ``"true"``). Every other value stays as it is, for :meth:`validate` to report.

        Args:
            data: Data to convert (not modified)
            schema: Schema dictionary to convert it for

        Example:
            >>> SchemaValidator.coerce_types({"n": "5"}, {"properties": {"n": {"type": "integer"}}})
            {'n': 5}
        """
        return _coerce(copy.deepcopy(data), Draft7Validator(schema))

    @staticmethod
    def extract_constraints(schema: Dict[str, Any]) -> Dict[str, Any]:
        """Extract validation constraints from a JSON schema.

        Extracts:
        - enum: Enumeration values for fields
        - minimum/maximum: Numeric constraints
        - minLength/maxLength: String length constraints
        - pattern: Regex patterns for string validation
        - minItems/maxItems: Array length constraints
        - format: String format constraints (e.g., date-time, email)

        Args:
            schema: JSON schema dictionary

        Returns:
            Dictionary mapping field paths to their constraints

        Example:
            >>> constraints = SchemaValidator.extract_constraints(schema)
            >>> print(constraints)
            {
                'age': {'minimum': 0, 'maximum': 120},
                'email': {'format': 'email'},
                'status': {'enum': ['active', 'inactive']}
            }
        """
        constraints = {}

        def collect_constraints(field_path: str, field_schema: Dict[str, Any]) -> None:
            """Callback to collect constraints for a field."""
            field_constraints = {}

            # Extract enum
            if "enum" in field_schema:
                field_constraints["enum"] = field_schema["enum"]

            # Extract numeric constraints
            if "minimum" in field_schema:
                field_constraints["minimum"] = field_schema["minimum"]
            if "maximum" in field_schema:
                field_constraints["maximum"] = field_schema["maximum"]
            if "exclusiveMinimum" in field_schema:
                field_constraints["exclusiveMinimum"] = field_schema["exclusiveMinimum"]
            if "exclusiveMaximum" in field_schema:
                field_constraints["exclusiveMaximum"] = field_schema["exclusiveMaximum"]

            # Extract string constraints
            if "minLength" in field_schema:
                field_constraints["minLength"] = field_schema["minLength"]
            if "maxLength" in field_schema:
                field_constraints["maxLength"] = field_schema["maxLength"]
            if "pattern" in field_schema:
                field_constraints["pattern"] = field_schema["pattern"]
            if "format" in field_schema:
                field_constraints["format"] = field_schema["format"]

            # Extract array constraints
            if "minItems" in field_schema:
                field_constraints["minItems"] = field_schema["minItems"]
            if "maxItems" in field_schema:
                field_constraints["maxItems"] = field_schema["maxItems"]
            if "uniqueItems" in field_schema:
                field_constraints["uniqueItems"] = field_schema["uniqueItems"]

            # Extract object constraints
            if "minProperties" in field_schema:
                field_constraints["minProperties"] = field_schema["minProperties"]
            if "maxProperties" in field_schema:
                field_constraints["maxProperties"] = field_schema["maxProperties"]

            if field_constraints:
                constraints[field_path] = field_constraints

        # Traverse schema and collect constraints
        traverse_schema_properties(schema, collect_constraints)

        return constraints

    @staticmethod
    def extract_required_fields(schema: Dict[str, Any], prefix: str = "") -> Set[str]:
        """Extract all required fields from a JSON schema.

        Args:
            schema: JSON schema dictionary
            prefix: Optional prefix for nested fields

        Returns:
            Set of required field paths

        Example:
            >>> required = SchemaValidator.extract_required_fields(schema)
            >>> print(required)
            {'name', 'age', 'address.street', 'address.city'}
        """
        required_fields = set()

        # Get top-level required fields
        if "required" in schema:
            for field in schema["required"]:
                field_path = build_field_path(prefix, field)
                required_fields.add(field_path)

        # Recursively process nested properties
        if "properties" in schema:
            for field_name, field_schema in schema["properties"].items():
                field_path = build_field_path(prefix, field_name)

                if isinstance(field_schema, dict):
                    # Check nested properties
                    if "properties" in field_schema or "required" in field_schema:
                        nested_required = SchemaValidator.extract_required_fields(
                            field_schema, prefix=field_path
                        )
                        required_fields.update(nested_required)

                    # Check array items
                    if "items" in field_schema and isinstance(field_schema["items"], dict):
                        if (
                            "properties" in field_schema["items"]
                            or "required" in field_schema["items"]
                        ):
                            item_required = SchemaValidator.extract_required_fields(
                                field_schema["items"], prefix=f"{field_path}.items"
                            )
                            required_fields.update(item_required)

        return required_fields

    @staticmethod
    def extract_data_types(schema: Dict[str, Any]) -> Dict[str, str]:
        """Extract data types for all fields in a JSON schema.

        Args:
            schema: JSON schema dictionary

        Returns:
            Dictionary mapping field paths to their types

        Example:
            >>> types = SchemaValidator.extract_data_types(schema)
            >>> print(types)
            {
                'name': 'string',
                'age': 'number',
                'tags': 'array',
                'address': 'object'
            }
        """
        data_types = {}

        def collect_types(field_path: str, field_schema: Dict[str, Any]) -> None:
            """Callback to collect type for a field."""
            if "type" in field_schema:
                data_types[field_path] = normalize_type(field_schema["type"])

            # Handle array items with explicit types
            if "items" in field_schema and isinstance(field_schema["items"], dict):
                if "type" in field_schema["items"] and "properties" not in field_schema["items"]:
                    data_types[f"{field_path}.items"] = normalize_type(
                        field_schema["items"]["type"]
                    )

        # Start extraction from root
        if "type" in schema:
            data_types["_root"] = normalize_type(schema["type"])

        # Traverse schema and collect types
        traverse_schema_properties(schema, collect_types)

        return data_types

    @staticmethod
    def get_field_schema(schema: Dict[str, Any], field_path: str) -> Optional[Dict[str, Any]]:
        """Get the schema for a specific field by path.

        Args:
            schema: JSON schema dictionary
            field_path: Dot-separated path to the field (e.g., 'address.street')

        Returns:
            Schema dictionary for the field, or None if not found

        Example:
            >>> field_schema = SchemaValidator.get_field_schema(schema, 'address.street')
            >>> print(field_schema)
            {'type': 'string', 'minLength': 1}
        """
        return get_field_schema_by_path(schema, field_path)

    @staticmethod
    def is_field_optional(schema: Dict[str, Any], field_path: str) -> bool:
        """Check if a field is optional (not required).

        Args:
            schema: JSON schema dictionary
            field_path: Dot-separated path to the field

        Returns:
            True if field is optional, False if required

        Example:
            >>> is_optional = SchemaValidator.is_field_optional(schema, 'phone')
            >>> print(is_optional)
            True
        """
        required_fields = SchemaValidator.extract_required_fields(schema)
        return field_path not in required_fields
