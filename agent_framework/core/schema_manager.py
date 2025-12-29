"""Schema Manager for Agent Framework.

This module provides a unified interface for schema operations by combining
SchemaLoader, SchemaValidator, and SchemaComparator functionality.

This is a facade class that maintains backward compatibility while delegating
to specialized classes for better separation of concerns.
"""

from pathlib import Path
from typing import Any, Dict, List, Tuple, Set, Optional

from .schema_loader import SchemaLoader
from .schema_validator import SchemaValidator
from .schema_comparator import SchemaComparator


class SchemaManager:
    """Manages JSON schema loading, validation, and comparison.

    This class provides a unified interface for all schema operations by
    combining three specialized classes:
    - SchemaLoader: Loads and resolves schemas from disk
    - SchemaValidator: Validates data and extracts schema information
    - SchemaComparator: Compares schemas to find shared elements

    The SchemaManager maintains backward compatibility with the original
    monolithic implementation while providing access to the underlying
    specialized classes for advanced use cases.

    Attributes:
        schema_directory: Path to the directory containing schema files
        loader: SchemaLoader instance for loading schemas
        validator: SchemaValidator instance for validation
        comparator: SchemaComparator instance for comparison

    Example:
        >>> manager = SchemaManager("./schemas")
        >>> schema = manager.get_resolved_schema("task_decomposer_output")
        >>> is_valid, errors = manager.validate(data, "task_decomposer_output")
        >>>
        >>> # Access specialized classes directly
        >>> constraints = manager.validator.extract_constraints(schema)
        >>> identical = manager.comparator.find_identical_fields(
        ...     input_schema,
        ...     output_schema
        ... )
    """

    def __init__(self, schema_directory: str = "./schemas/"):
        """Initialize the SchemaManager.

        Args:
            schema_directory: Path to directory containing schema files.
                Defaults to "./schemas/". The directory will be created
                if it doesn't exist.

        Raises:
            ValueError: If schema_directory path is invalid
        """
        self.schema_directory = Path(schema_directory)

        # Initialize specialized components
        self.loader = SchemaLoader(schema_directory)
        self.validator = SchemaValidator()
        self.comparator = SchemaComparator()

    # ========================================================================
    # Schema Loading Methods (delegated to SchemaLoader)
    # ========================================================================

    def load_schema(self, schema_name: str) -> Dict[str, Any]:
        """Load a JSON schema file from disk.

        This method loads the raw schema without resolving $ref pointers.
        Use get_resolved_schema() for a fully resolved schema.

        Args:
            schema_name: Name of the schema file (with or without .json extension)

        Returns:
            Raw schema dictionary loaded from file

        Raises:
            FileNotFoundError: If schema file doesn't exist
            json.JSONDecodeError: If schema file contains invalid JSON

        Example:
            >>> schema = manager.load_schema("task_decomposer_output")
        """
        return self.loader.load_schema(schema_name)

    def get_resolved_schema(self, schema_name: str) -> Dict[str, Any]:
        """Get a fully resolved schema with all $ref pointers expanded.

        This method resolves all $ref pointers in the schema, including
        nested references and references to external files. The resolved
        schema is cached for performance.

        Args:
            schema_name: Name of the schema file (with or without .json extension)

        Returns:
            Fully resolved schema dictionary with all $ref expanded

        Raises:
            FileNotFoundError: If schema file doesn't exist
            RefResolutionError: If a $ref cannot be resolved
            SchemaError: If the schema itself is invalid

        Example:
            >>> resolved = manager.get_resolved_schema("task_decomposer_output")
        """
        return self.loader.get_resolved_schema(schema_name)

    def preload_schemas(self, schema_names: List[str]) -> None:
        """Preload and resolve multiple schemas for better performance.

        This method loads and resolves multiple schemas in advance,
        useful for initialization to avoid lazy-loading delays.

        Args:
            schema_names: List of schema names to preload

        Raises:
            FileNotFoundError: If any schema file doesn't exist
            RefResolutionError: If any $ref cannot be resolved
            SchemaError: If any schema is invalid

        Example:
            >>> manager.preload_schemas([
            ...     "task_decomposer_input",
            ...     "task_decomposer_output",
            ...     "task_clarifier_output"
            ... ])
        """
        self.loader.preload_schemas(schema_names)

    def clear_cache(self) -> None:
        """Clear all cached schemas.

        This forces schemas to be reloaded from disk on next access.
        Useful for development when schemas are being modified.

        Example:
            >>> manager.clear_cache()  # Reload schemas from disk
        """
        self.loader.clear_cache()

    # ========================================================================
    # Validation Methods (delegated to SchemaValidator)
    # ========================================================================

    def validate(
        self,
        data: Dict[str, Any],
        schema_name: str
    ) -> Tuple[bool, List[str]]:
        """Validate data against a named schema.

        Args:
            data: Data to validate (must be a dictionary)
            schema_name: Name of schema to validate against

        Returns:
            Tuple of (is_valid, error_messages):
                - is_valid: True if data is valid, False otherwise
                - error_messages: List of human-readable error messages
                  (empty if valid)

        Example:
            >>> is_valid, errors = manager.validate(data, "task_decomposer_output")
            >>> if not is_valid:
            ...     for error in errors:
            ...         print(f"  - {error}")
        """
        schema = self.get_resolved_schema(schema_name)
        return self.validate_with_schema(data, schema)

    @staticmethod
    def validate_with_schema(
        data: Dict[str, Any],
        schema: Dict[str, Any]
    ) -> Tuple[bool, List[str]]:
        """Validate data against a provided schema object.

        This is a static method that can be used for runtime validation
        without loading stored schemas from files.

        Args:
            data: Data to validate (must be a dictionary)
            schema: Schema dictionary to validate against

        Returns:
            Tuple of (is_valid, error_messages):
                - is_valid: True if data is valid, False otherwise
                - error_messages: List of human-readable error messages
                  (empty if valid)

        Example:
            >>> schema = manager.get_resolved_schema("task_decomposer_output")
            >>> is_valid, errors = SchemaManager.validate_with_schema(data, schema)
        """
        return SchemaValidator.validate(data, schema)

    def extract_constraints(self, schema_name: str) -> Dict[str, Any]:
        """Extract validation constraints from a named schema.

        Args:
            schema_name: Name of the schema

        Returns:
            Dictionary mapping field paths to their constraints

        Example:
            >>> constraints = manager.extract_constraints("task_decomposer_output")
            >>> print(constraints)
        """
        schema = self.get_resolved_schema(schema_name)
        return self.validator.extract_constraints(schema)

    def extract_required_fields(self, schema_name: str) -> Set[str]:
        """Extract all required fields from a named schema.

        Args:
            schema_name: Name of the schema

        Returns:
            Set of required field paths

        Example:
            >>> required = manager.extract_required_fields("task_decomposer_output")
            >>> print(required)
        """
        schema = self.get_resolved_schema(schema_name)
        return self.validator.extract_required_fields(schema)

    def extract_data_types(self, schema_name: str) -> Dict[str, str]:
        """Extract data types for all fields in a named schema.

        Args:
            schema_name: Name of the schema

        Returns:
            Dictionary mapping field paths to their types

        Example:
            >>> types = manager.extract_data_types("task_decomposer_output")
            >>> print(types)
        """
        schema = self.get_resolved_schema(schema_name)
        return self.validator.extract_data_types(schema)

    # ========================================================================
    # Schema Comparison Methods (delegated to SchemaComparator)
    # ========================================================================

    def find_identical_fields(
        self,
        input_schema_name: str,
        output_schema_name: str
    ) -> Set[str]:
        """Find fields that appear in both input and output schemas.

        Args:
            input_schema_name: Name of the input schema
            output_schema_name: Name of the output schema

        Returns:
            Set of field paths that exist in both schemas

        Example:
            >>> identical = manager.find_identical_fields(
            ...     "task_decomposer_input",
            ...     "task_decomposer_output"
            ... )
        """
        input_schema = self.get_resolved_schema(input_schema_name)
        output_schema = self.get_resolved_schema(output_schema_name)
        return self.comparator.find_identical_fields(input_schema, output_schema)

    def find_derived_fields(
        self,
        input_schema_name: str,
        output_schema_name: str
    ) -> Dict[str, Any]:
        """Find fields in output that need to be derived from input.

        Args:
            input_schema_name: Name of the input schema
            output_schema_name: Name of the output schema

        Returns:
            Dictionary mapping field paths to their schema definitions
            for fields that must be derived

        Example:
            >>> derived = manager.find_derived_fields(
            ...     "task_decomposer_input",
            ...     "task_decomposer_output"
            ... )
        """
        input_schema = self.get_resolved_schema(input_schema_name)
        output_schema = self.get_resolved_schema(output_schema_name)
        return self.comparator.find_derived_fields(input_schema, output_schema)

    def get_transformation_summary(
        self,
        input_schema_name: str,
        output_schema_name: str
    ) -> Dict[str, Any]:
        """Get a comprehensive summary of schema transformations needed.

        Args:
            input_schema_name: Name of the input schema
            output_schema_name: Name of the output schema

        Returns:
            Dictionary containing transformation details

        Example:
            >>> summary = manager.get_transformation_summary(
            ...     "task_decomposer_input",
            ...     "task_decomposer_output"
            ... )
        """
        input_schema = self.get_resolved_schema(input_schema_name)
        output_schema = self.get_resolved_schema(output_schema_name)
        return self.comparator.get_transformation_summary(input_schema, output_schema)

    # ========================================================================
    # Legacy Internal Methods (for backward compatibility)
    # ========================================================================

    @property
    def _schema_cache(self) -> Dict[str, Dict[str, Any]]:
        """Access to loader's schema cache for backward compatibility."""
        return self.loader._schema_cache

    @property
    def _resolved_cache(self) -> Dict[str, Dict[str, Any]]:
        """Access to loader's resolved cache for backward compatibility."""
        return self.loader._resolved_cache

    @property
    def _lock(self):
        """Access to loader's lock for backward compatibility."""
        return self.loader._lock
