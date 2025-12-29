"""Schema Validator for Agent Framework.

This module provides schema validation and constraint extraction functionality.
"""

import json
from typing import Any, Dict, List, Tuple, Optional, Set

from jsonschema import Draft7Validator, ValidationError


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
    def validate(
        data: Dict[str, Any],
        schema: Dict[str, Any]
    ) -> Tuple[bool, List[str]]:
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
            path = '.'.join(str(p) for p in error.absolute_path) if error.absolute_path else 'root'
            message = f"At '{path}': {error.message}"

            # Add schema path context if available
            if error.schema_path:
                schema_path = '.'.join(str(p) for p in error.schema_path)
                message += f" (schema path: {schema_path})"

            errors.append(message)

        is_valid = len(errors) == 0
        return is_valid, errors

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

        def extract_from_properties(
            properties: Dict[str, Any],
            prefix: str = ""
        ) -> None:
            """Recursively extract constraints from properties."""
            for field_name, field_schema in properties.items():
                field_path = f"{prefix}.{field_name}" if prefix else field_name
                field_constraints = {}

                # Extract enum
                if 'enum' in field_schema:
                    field_constraints['enum'] = field_schema['enum']

                # Extract numeric constraints
                if 'minimum' in field_schema:
                    field_constraints['minimum'] = field_schema['minimum']
                if 'maximum' in field_schema:
                    field_constraints['maximum'] = field_schema['maximum']
                if 'exclusiveMinimum' in field_schema:
                    field_constraints['exclusiveMinimum'] = field_schema['exclusiveMinimum']
                if 'exclusiveMaximum' in field_schema:
                    field_constraints['exclusiveMaximum'] = field_schema['exclusiveMaximum']

                # Extract string constraints
                if 'minLength' in field_schema:
                    field_constraints['minLength'] = field_schema['minLength']
                if 'maxLength' in field_schema:
                    field_constraints['maxLength'] = field_schema['maxLength']
                if 'pattern' in field_schema:
                    field_constraints['pattern'] = field_schema['pattern']
                if 'format' in field_schema:
                    field_constraints['format'] = field_schema['format']

                # Extract array constraints
                if 'minItems' in field_schema:
                    field_constraints['minItems'] = field_schema['minItems']
                if 'maxItems' in field_schema:
                    field_constraints['maxItems'] = field_schema['maxItems']
                if 'uniqueItems' in field_schema:
                    field_constraints['uniqueItems'] = field_schema['uniqueItems']

                # Extract object constraints
                if 'minProperties' in field_schema:
                    field_constraints['minProperties'] = field_schema['minProperties']
                if 'maxProperties' in field_schema:
                    field_constraints['maxProperties'] = field_schema['maxProperties']

                if field_constraints:
                    constraints[field_path] = field_constraints

                # Recursively process nested properties
                if 'properties' in field_schema:
                    extract_from_properties(
                        field_schema['properties'],
                        prefix=field_path
                    )

                # Process array items
                if 'items' in field_schema and isinstance(field_schema['items'], dict):
                    if 'properties' in field_schema['items']:
                        extract_from_properties(
                            field_schema['items']['properties'],
                            prefix=f"{field_path}.items"
                        )

        # Start extraction from root properties
        if 'properties' in schema:
            extract_from_properties(schema['properties'])

        return constraints

    @staticmethod
    def extract_required_fields(
        schema: Dict[str, Any],
        prefix: str = ""
    ) -> Set[str]:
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
        if 'required' in schema:
            for field in schema['required']:
                field_path = f"{prefix}.{field}" if prefix else field
                required_fields.add(field_path)

        # Recursively process nested properties
        if 'properties' in schema:
            for field_name, field_schema in schema['properties'].items():
                field_path = f"{prefix}.{field_name}" if prefix else field_name

                if isinstance(field_schema, dict):
                    # Check nested properties
                    if 'properties' in field_schema or 'required' in field_schema:
                        nested_required = SchemaValidator.extract_required_fields(
                            field_schema,
                            prefix=field_path
                        )
                        required_fields.update(nested_required)

                    # Check array items
                    if 'items' in field_schema and isinstance(field_schema['items'], dict):
                        if 'properties' in field_schema['items'] or 'required' in field_schema['items']:
                            item_required = SchemaValidator.extract_required_fields(
                                field_schema['items'],
                                prefix=f"{field_path}.items"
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

        def extract_types_from_properties(
            properties: Dict[str, Any],
            prefix: str = ""
        ) -> None:
            """Recursively extract types from properties."""
            for field_name, field_schema in properties.items():
                field_path = f"{prefix}.{field_name}" if prefix else field_name

                if isinstance(field_schema, dict):
                    # Get the type
                    if 'type' in field_schema:
                        field_type = field_schema['type']
                        # Handle multiple types
                        if isinstance(field_type, list):
                            field_type = ' | '.join(field_type)
                        data_types[field_path] = field_type

                    # Recursively process nested properties
                    if 'properties' in field_schema:
                        extract_types_from_properties(
                            field_schema['properties'],
                            prefix=field_path
                        )

                    # Process array items
                    if 'items' in field_schema and isinstance(field_schema['items'], dict):
                        if 'properties' in field_schema['items']:
                            extract_types_from_properties(
                                field_schema['items']['properties'],
                                prefix=f"{field_path}.items"
                            )
                        elif 'type' in field_schema['items']:
                            data_types[f"{field_path}.items"] = field_schema['items']['type']

        # Start extraction from root
        if 'type' in schema:
            data_types['_root'] = schema['type']

        if 'properties' in schema:
            extract_types_from_properties(schema['properties'])

        return data_types

    @staticmethod
    def get_field_schema(
        schema: Dict[str, Any],
        field_path: str
    ) -> Optional[Dict[str, Any]]:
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
        parts = field_path.split('.')
        current_schema = schema

        for part in parts:
            if 'properties' not in current_schema:
                return None

            if part not in current_schema['properties']:
                return None

            current_schema = current_schema['properties'][part]

        return current_schema

    @staticmethod
    def is_field_optional(
        schema: Dict[str, Any],
        field_path: str
    ) -> bool:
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
