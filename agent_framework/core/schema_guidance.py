"""
SchemaGuidance: a schema as text guidance for LLM prompts, at three levels of detail.

Provides different levels of schema guidance for LLM consumption:
- Simple: Basic constraints (enums, min/max, patterns)
- Enhanced: Simple + data types + mandatory/optional flags
- Full: Enhanced + JSON paths + descriptions
"""

from typing import Dict

from agent_framework.core.schema_utils import extract_field_paths, get_field_schema_by_path
from agent_framework.core.schema_validator import SchemaValidator


class SchemaGuidance:
    """
    Generates human-readable schema guidance at different detail levels.

    This class takes a valid JSON schema and produces formatted guidance strings
    suitable for LLM prompts. It uses schema utility functions to extract and
    format schema information.
    """

    def __init__(self, schema: Dict):
        """
        Initialize with a valid JSON schema.

        Args:
            schema: A dictionary representing a valid JSON schema
        """
        self.schema = schema
        self.validator = SchemaValidator()

    def generate_simple_guide(self) -> str:
        """
        Generate simple schema guidance showing only constraints.

        Includes: enums, min/max values, length constraints, patterns

        Example output:
        - priority: must be one of ['low', 'medium', 'high', 'critical']
        - estimated_complexity: must be between 1 and 10
        - execution_description: must have a length between 2 and 1000 characters
        - subtask_id: must match pattern ^ST[0-9]{3}$

        Returns:
            Formatted string with constraint information
        """
        constraints = self.validator.extract_constraints(self.schema)
        field_paths = extract_field_paths(self.schema)

        # Sort field paths for consistent output
        sorted_paths = sorted(field_paths)

        lines = []
        for path in sorted_paths:
            # Skip the root path
            if path == "_root":
                continue

            # Get the simple field name (last part of path)
            field_name = path.split(".")[-1]

            if path in constraints:
                constraint_text = self._format_constraints(constraints[path])
                if constraint_text:
                    lines.append(f"- {field_name}: {constraint_text}")

        return "\n".join(lines) if lines else "No constraints defined"

    def generate_enhanced_guide(self) -> str:
        """
        Generate enhanced schema guidance with types and mandatory/optional flags.

        Includes: everything from simple + data types + required/optional status

        Example output:
        Mandatory elements:
        - priority (type: string): must be one of ['low', 'medium', 'high', 'critical']
        - subtask_id (type: string): must match pattern ^ST[0-9]{3}$
        Optional elements:
        - estimated_complexity (type: integer): must be between 1 and 10
        - execution_description (type: string): must have a length between 2 and 1000 characters

        Returns:
            Formatted string with type and requirement information
        """
        constraints = self.validator.extract_constraints(self.schema)
        data_types = self.validator.extract_data_types(self.schema)
        required_fields = self.validator.extract_required_fields(self.schema)
        field_paths = extract_field_paths(self.schema)

        # Sort field paths
        sorted_paths = sorted(field_paths)

        mandatory_lines = []
        optional_lines = []

        for path in sorted_paths:
            # Skip the root path
            if path == "_root":
                continue

            # Get the simple field name (last part of path)
            field_name = path.split(".")[-1]

            # Get type information
            field_type = data_types.get(path, "unknown")

            # Build the field description
            type_info = f"{field_name} (type: {field_type})"

            # Add constraints if any
            constraint_text = ""
            if path in constraints:
                constraint_text = self._format_constraints(constraints[path])

            # Combine type and constraints
            if constraint_text:
                field_desc = f"- {type_info}: {constraint_text}"
            else:
                field_desc = f"- {type_info}"

            # Categorize as mandatory or optional
            if path in required_fields:
                mandatory_lines.append(field_desc)
            else:
                optional_lines.append(field_desc)

        # Build output
        result = []
        if mandatory_lines:
            result.append("Mandatory elements:")
            result.extend(mandatory_lines)
        if optional_lines:
            if result:
                result.append("")
            result.append("Optional elements:")
            result.extend(optional_lines)

        return "\n".join(result) if result else "No schema elements defined"

    def generate_full_guide(self) -> str:
        """
        Generate full schema guidance with paths, types, constraints, and descriptions.

        Includes: everything from enhanced + full JSON paths + field descriptions

        Example output:
        Mandatory elements:
        - subtask.priority (type: string): must be one of ['low', 'medium', 'high', 'critical'] // Priority level for execution
        - subtask.metadata.subtask_id (type: string): must match pattern ^ST[0-9]{3}$ // Unique identifier
        Optional elements:
        - subtask.additional_properties.estimated_complexity (type: integer): must be between 1 and 10 // Complexity estimate
        - subtask.execution_description (type: string): must have a length between 2 and 1000 characters // Execution details

        Returns:
            Formatted string with complete schema information including paths and descriptions
        """
        constraints = self.validator.extract_constraints(self.schema)
        data_types = self.validator.extract_data_types(self.schema)
        required_fields = self.validator.extract_required_fields(self.schema)
        field_paths = extract_field_paths(self.schema)

        # Sort field paths
        sorted_paths = sorted(field_paths)

        mandatory_lines = []
        optional_lines = []

        for path in sorted_paths:
            # Skip the root path
            if path == "_root":
                continue

            # Use full path
            field_path = path

            # Get type information
            field_type = data_types.get(path, "unknown")

            # Get field schema for description
            field_schema = get_field_schema_by_path(self.schema, path)
            description = ""
            if field_schema and isinstance(field_schema, dict):
                description = field_schema.get("description", "")

            # Build the field description
            type_info = f"{field_path} (type: {field_type})"

            # Add constraints if any
            constraint_text = ""
            if path in constraints:
                constraint_text = self._format_constraints(constraints[path])

            # Combine type, constraints, and description
            if constraint_text and description:
                field_desc = f"- {type_info}: {constraint_text} // {description}"
            elif constraint_text:
                field_desc = f"- {type_info}: {constraint_text}"
            elif description:
                field_desc = f"- {type_info} // {description}"
            else:
                field_desc = f"- {type_info}"

            # Categorize as mandatory or optional
            if path in required_fields:
                mandatory_lines.append(field_desc)
            else:
                optional_lines.append(field_desc)

        # Build output
        result = []
        if mandatory_lines:
            result.append("Mandatory elements:")
            result.extend(mandatory_lines)
        if optional_lines:
            if result:
                result.append("")
            result.append("Optional elements:")
            result.extend(optional_lines)

        return "\n".join(result) if result else "No schema elements defined"

    def _format_constraints(self, constraints: Dict) -> str:
        """
        Format constraint dictionary into human-readable text.

        Args:
            constraints: Dictionary of constraint key-value pairs

        Returns:
            Formatted constraint description
        """
        parts = []

        # Handle enum
        if "enum" in constraints:
            enum_values = constraints["enum"]
            parts.append(f"must be one of {enum_values}")

        # Handle numeric ranges
        has_min = "minimum" in constraints or "exclusiveMinimum" in constraints
        has_max = "maximum" in constraints or "exclusiveMaximum" in constraints

        if has_min and has_max:
            min_val = constraints.get("minimum", constraints.get("exclusiveMinimum"))
            max_val = constraints.get("maximum", constraints.get("exclusiveMaximum"))
            parts.append(f"must be between {min_val} and {max_val}")
        elif has_min:
            min_val = constraints.get("minimum", constraints.get("exclusiveMinimum"))
            parts.append(f"must be at least {min_val}")
        elif has_max:
            max_val = constraints.get("maximum", constraints.get("exclusiveMaximum"))
            parts.append(f"must be at most {max_val}")

        # Handle string length
        has_min_len = "minLength" in constraints
        has_max_len = "maxLength" in constraints

        if has_min_len and has_max_len:
            min_len = constraints["minLength"]
            max_len = constraints["maxLength"]
            parts.append(f"must have a length between {min_len} and {max_len} characters")
        elif has_min_len:
            min_len = constraints["minLength"]
            parts.append(f"must have at least {min_len} characters")
        elif has_max_len:
            max_len = constraints["maxLength"]
            parts.append(f"must have at most {max_len} characters")

        # Handle array length
        has_min_items = "minItems" in constraints
        has_max_items = "maxItems" in constraints

        if has_min_items and has_max_items:
            min_items = constraints["minItems"]
            max_items = constraints["maxItems"]
            parts.append(f"must have between {min_items} and {max_items} items")
        elif has_min_items:
            min_items = constraints["minItems"]
            parts.append(f"must have at least {min_items} items")
        elif has_max_items:
            max_items = constraints["maxItems"]
            parts.append(f"must have at most {max_items} items")

        # Handle pattern
        if "pattern" in constraints:
            pattern = constraints["pattern"]
            parts.append(f"must match pattern {pattern}")

        # Handle format
        if "format" in constraints:
            format_type = constraints["format"]
            parts.append(f"must be valid {format_type} format")

        # Handle uniqueItems
        if constraints.get("uniqueItems"):
            parts.append("must have unique items")

        return "; ".join(parts)
