"""Schema Comparator for Agent Framework.

This module provides schema comparison functionality for identifying shared elements
between input and output schemas.
"""

from typing import Any, Dict, List, Set, Tuple


class SchemaComparator:
    """Compares input and output schemas to identify shared elements.

    This class is responsible for:
    - Identifying fields present in both input and output schemas
    - Finding fields that need to be derived from input to output
    - Detecting schema structure similarities
    - Supporting data transformation planning

    The SchemaComparator is stateless and can be used as a static utility.

    Example:
        >>> comparator = SchemaComparator()
        >>> identical = comparator.find_identical_fields(input_schema, output_schema)
        >>> derived = comparator.find_derived_fields(input_schema, output_schema)
    """

    @staticmethod
    def find_identical_fields(
        input_schema: Dict[str, Any],
        output_schema: Dict[str, Any]
    ) -> Set[str]:
        """Find fields that appear in both input and output schemas.

        These are fields that can be directly passed through from input to output
        without transformation.

        Args:
            input_schema: Input JSON schema
            output_schema: Output JSON schema

        Returns:
            Set of field paths that exist in both schemas

        Example:
            >>> identical = SchemaComparator.find_identical_fields(
            ...     input_schema,
            ...     output_schema
            ... )
            >>> print(identical)
            {'task_id', 'user_context', 'timestamp'}
        """
        input_fields = SchemaComparator._extract_field_paths(input_schema)
        output_fields = SchemaComparator._extract_field_paths(output_schema)

        # Find intersection
        return input_fields & output_fields

    @staticmethod
    def find_derived_fields(
        input_schema: Dict[str, Any],
        output_schema: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Find fields in output that need to be derived from input.

        These are fields that exist in the output schema but not in the input,
        indicating they must be computed or transformed from input data.

        Args:
            input_schema: Input JSON schema
            output_schema: Output JSON schema

        Returns:
            Dictionary mapping field paths to their schema definitions
            for fields that must be derived

        Example:
            >>> derived = SchemaComparator.find_derived_fields(
            ...     input_schema,
            ...     output_schema
            ... )
            >>> print(derived)
            {
                'analysis': {'type': 'string'},
                'confidence': {'type': 'number', 'minimum': 0, 'maximum': 1}
            }
        """
        input_fields = SchemaComparator._extract_field_paths(input_schema)
        output_fields = SchemaComparator._extract_field_paths(output_schema)

        # Find fields only in output
        derived_field_paths = output_fields - input_fields

        # Extract schema definitions for derived fields
        derived_fields = {}
        for field_path in derived_field_paths:
            field_schema = SchemaComparator._get_field_schema_by_path(
                output_schema,
                field_path
            )
            if field_schema:
                derived_fields[field_path] = field_schema

        return derived_fields

    @staticmethod
    def find_field_type_changes(
        input_schema: Dict[str, Any],
        output_schema: Dict[str, Any]
    ) -> Dict[str, Tuple[str, str]]:
        """Find fields where type changes between input and output.

        These fields exist in both schemas but with different types,
        indicating a type transformation is required.

        Args:
            input_schema: Input JSON schema
            output_schema: Output JSON schema

        Returns:
            Dictionary mapping field paths to (input_type, output_type) tuples

        Example:
            >>> type_changes = SchemaComparator.find_field_type_changes(
            ...     input_schema,
            ...     output_schema
            ... )
            >>> print(type_changes)
            {'timestamp': ('string', 'number')}
        """
        identical_fields = SchemaComparator.find_identical_fields(
            input_schema,
            output_schema
        )

        type_changes = {}

        for field_path in identical_fields:
            input_field = SchemaComparator._get_field_schema_by_path(
                input_schema,
                field_path
            )
            output_field = SchemaComparator._get_field_schema_by_path(
                output_schema,
                field_path
            )

            if input_field and output_field:
                input_type = input_field.get('type', 'unknown')
                output_type = output_field.get('type', 'unknown')

                # Handle multiple types
                if isinstance(input_type, list):
                    input_type = ' | '.join(input_type)
                if isinstance(output_type, list):
                    output_type = ' | '.join(output_type)

                if input_type != output_type:
                    type_changes[field_path] = (input_type, output_type)

        return type_changes

    @staticmethod
    def get_transformation_summary(
        input_schema: Dict[str, Any],
        output_schema: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Get a comprehensive summary of schema transformations needed.

        Args:
            input_schema: Input JSON schema
            output_schema: Output JSON schema

        Returns:
            Dictionary containing:
                - passthrough_fields: Fields that can be copied directly
                - derived_fields: Fields that must be computed
                - type_changes: Fields requiring type conversion
                - input_only_fields: Fields only in input (may be dropped)
                - output_only_fields: Fields only in output (must be generated)

        Example:
            >>> summary = SchemaComparator.get_transformation_summary(
            ...     input_schema,
            ...     output_schema
            ... )
            >>> print(f"Passthrough: {len(summary['passthrough_fields'])}")
            >>> print(f"Derived: {len(summary['derived_fields'])}")
        """
        input_fields = SchemaComparator._extract_field_paths(input_schema)
        output_fields = SchemaComparator._extract_field_paths(output_schema)

        identical_fields = input_fields & output_fields
        type_changes = SchemaComparator.find_field_type_changes(
            input_schema,
            output_schema
        )

        # Passthrough fields are identical fields without type changes
        passthrough_fields = identical_fields - set(type_changes.keys())

        return {
            'passthrough_fields': sorted(list(passthrough_fields)),
            'derived_fields': SchemaComparator.find_derived_fields(
                input_schema,
                output_schema
            ),
            'type_changes': type_changes,
            'input_only_fields': sorted(list(input_fields - output_fields)),
            'output_only_fields': sorted(list(output_fields - input_fields))
        }

    @staticmethod
    def _extract_field_paths(
        schema: Dict[str, Any],
        prefix: str = ""
    ) -> Set[str]:
        """Recursively extract all field paths from a schema.

        Args:
            schema: JSON schema dictionary
            prefix: Current path prefix for nested fields

        Returns:
            Set of all field paths in the schema
        """
        field_paths = set()

        if 'properties' not in schema:
            return field_paths

        for field_name, field_schema in schema['properties'].items():
            field_path = f"{prefix}.{field_name}" if prefix else field_name
            field_paths.add(field_path)

            if isinstance(field_schema, dict):
                # Recursively process nested properties
                if 'properties' in field_schema:
                    nested_paths = SchemaComparator._extract_field_paths(
                        field_schema,
                        prefix=field_path
                    )
                    field_paths.update(nested_paths)

                # Process array items
                if 'items' in field_schema and isinstance(field_schema['items'], dict):
                    if 'properties' in field_schema['items']:
                        item_paths = SchemaComparator._extract_field_paths(
                            field_schema['items'],
                            prefix=f"{field_path}.items"
                        )
                        field_paths.update(item_paths)

        return field_paths

    @staticmethod
    def _get_field_schema_by_path(
        schema: Dict[str, Any],
        field_path: str
    ) -> Dict[str, Any] | None:
        """Get the schema definition for a specific field path.

        Args:
            schema: JSON schema dictionary
            field_path: Dot-separated field path

        Returns:
            Field schema dictionary or None if not found
        """
        parts = field_path.split('.')
        current_schema = schema

        for i, part in enumerate(parts):
            # Handle array items
            if part == 'items':
                if 'items' in current_schema:
                    current_schema = current_schema['items']
                    continue
                else:
                    return None

            # Navigate through properties
            if 'properties' not in current_schema:
                return None

            if part not in current_schema['properties']:
                return None

            current_schema = current_schema['properties'][part]

        return current_schema

    @staticmethod
    def compare_required_fields(
        input_schema: Dict[str, Any],
        output_schema: Dict[str, Any]
    ) -> Dict[str, List[str]]:
        """Compare required fields between input and output schemas.

        Args:
            input_schema: Input JSON schema
            output_schema: Output JSON schema

        Returns:
            Dictionary with:
                - common_required: Fields required in both schemas
                - input_required_only: Fields only required in input
                - output_required_only: Fields only required in output

        Example:
            >>> comparison = SchemaComparator.compare_required_fields(
            ...     input_schema,
            ...     output_schema
            ... )
            >>> print(comparison['output_required_only'])
            ['analysis', 'confidence', 'recommendations']
        """
        input_required = set(input_schema.get('required', []))
        output_required = set(output_schema.get('required', []))

        return {
            'common_required': sorted(list(input_required & output_required)),
            'input_required_only': sorted(list(input_required - output_required)),
            'output_required_only': sorted(list(output_required - input_required))
        }
