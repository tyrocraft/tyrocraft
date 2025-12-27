"""Schema Manager for Agent Framework.

This module provides centralized schema loading, resolution, and validation
for the agent-builder framework.
"""

import json
import os
from pathlib import Path
from threading import Lock
from typing import Any, Dict, List, Optional, Tuple

import jsonschema
from jsonschema import RefResolver, ValidationError, Draft7Validator
from jsonschema.exceptions import SchemaError, RefResolutionError


class SchemaManager:
    """Manages JSON schema loading, resolution, and validation.

    This class provides a centralized interface for all schema operations,
    including loading schemas from disk, resolving $ref pointers, validating
    data against schemas, and caching resolved schemas for performance.

    The SchemaManager is thread-safe and supports concurrent usage.

    Attributes:
        schema_directory: Path to the directory containing schema files
        _schema_cache: Cache of loaded raw schemas
        _resolved_cache: Cache of fully resolved schemas
        _lock: Thread lock for cache operations

    Example:
        >>> manager = SchemaManager("./schemas")
        >>> schema = manager.get_resolved_schema("task_decomposer_output")
        >>> is_valid, errors = manager.validate(data, "task_decomposer_output")
        >>> if not is_valid:
        ...     print(f"Validation errors: {errors}")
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
        self._schema_cache: Dict[str, Dict[str, Any]] = {}
        self._resolved_cache: Dict[str, Dict[str, Any]] = {}
        self._lock = Lock()

        # Create schema directory if it doesn't exist
        self.schema_directory.mkdir(parents=True, exist_ok=True)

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
        # Check cache first
        if schema_name in self._schema_cache:
            return self._schema_cache[schema_name]

        # Normalize schema name (add .json if missing)
        if not schema_name.endswith('.json'):
            schema_file = schema_name + '.json'
        else:
            schema_file = schema_name
            schema_name = schema_name[:-5]  # Remove .json for cache key

        schema_path = self.schema_directory / schema_file

        # Check if file exists
        if not schema_path.exists():
            raise FileNotFoundError(
                f"Schema file not found: {schema_path}\n"
                f"Schema directory: {self.schema_directory}\n"
                f"Looking for: {schema_file}"
            )

        # Load schema from file
        try:
            with open(schema_path, 'r', encoding='utf-8') as f:
                schema = json.load(f)
        except json.JSONDecodeError as e:
            raise json.JSONDecodeError(
                f"Invalid JSON in schema file {schema_path}: {e.msg}",
                e.doc,
                e.pos
            )

        # Validate that loaded data is a dict
        if not isinstance(schema, dict):
            raise ValueError(
                f"Schema file {schema_path} must contain a JSON object, "
                f"got {type(schema).__name__}"
            )

        # Cache and return
        with self._lock:
            self._schema_cache[schema_name] = schema

        return schema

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
        # Normalize schema name
        normalized_name = schema_name.replace('.json', '')

        # Check cache first
        if normalized_name in self._resolved_cache:
            return self._resolved_cache[normalized_name]

        # Load raw schema
        schema = self.load_schema(normalized_name)

        # Create resolver for this schema
        schema_path = self.schema_directory / f"{normalized_name}.json"
        schema_uri = schema_path.as_uri()

        # Create a custom resolver that can handle relative paths
        resolver = RefResolver(
            base_uri=schema_uri,
            referrer=schema,
            store={},
            handlers={
                'file': self._file_uri_handler
            }
        )

        # Resolve all references
        try:
            resolved_schema = self._resolve_refs(schema, resolver)
        except RefResolutionError as e:
            raise RefResolutionError(
                f"Failed to resolve $ref in schema '{normalized_name}': {e}"
            )

        # Validate the resolved schema
        try:
            Draft7Validator.check_schema(resolved_schema)
        except SchemaError as e:
            raise SchemaError(
                f"Invalid schema '{normalized_name}' after resolution: {e}"
            )

        # Cache and return
        with self._lock:
            self._resolved_cache[normalized_name] = resolved_schema

        return resolved_schema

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
        for schema_name in schema_names:
            self.get_resolved_schema(schema_name)

    def clear_cache(self) -> None:
        """Clear all cached schemas.

        This forces schemas to be reloaded from disk on next access.
        Useful for development when schemas are being modified.

        Example:
            >>> manager.clear_cache()  # Reload schemas from disk
        """
        with self._lock:
            self._schema_cache.clear()
            self._resolved_cache.clear()

    def _resolve_refs(
        self,
        schema: Any,
        resolver: RefResolver
    ) -> Any:
        """Recursively resolve all $ref pointers in a schema.

        Args:
            schema: Schema or sub-schema to resolve
            resolver: RefResolver instance for resolving references

        Returns:
            Resolved schema with all $ref expanded
        """
        if isinstance(schema, dict):
            if '$ref' in schema:
                # Resolve the reference
                ref_url = schema['$ref']
                with resolver.resolving(ref_url) as resolved:
                    # Recursively resolve the referenced schema
                    return self._resolve_refs(resolved, resolver)
            else:
                # Recursively resolve nested objects
                return {
                    key: self._resolve_refs(value, resolver)
                    for key, value in schema.items()
                }
        elif isinstance(schema, list):
            # Recursively resolve arrays
            return [self._resolve_refs(item, resolver) for item in schema]
        else:
            # Return primitive values as-is
            return schema

    def _file_uri_handler(self, uri: str) -> Dict[str, Any]:
        """Handle file:// URI references.

        Args:
            uri: File URI to load

        Returns:
            Loaded schema from file
        """
        # Convert file:// URI to path
        if uri.startswith('file://'):
            path = Path(uri[7:])  # Remove 'file://'
        else:
            path = Path(uri)

        # Load and return schema
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
