"""Shared helpers for field paths in schemas and data, schema types and traversal."""

from typing import Any, Callable, Dict, Optional, Set


def build_field_path(prefix: str, field_name: str) -> str:
    """Build a field path with proper prefix handling.

    Args:
        prefix: Current path prefix
        field_name: Field name to append

    Returns:
        Combined field path

    Example:
        >>> build_field_path("", "name")
        'name'
        >>> build_field_path("address", "street")
        'address.street'
    """
    return f"{prefix}.{field_name}" if prefix else field_name


def normalize_type(type_value: Any) -> str:
    """Normalize type values to handle both single types and lists.

    Args:
        type_value: Type value from schema (string or list of strings)

    Returns:
        Normalized type string

    Example:
        >>> normalize_type("string")
        'string'
        >>> normalize_type(["string", "null"])
        'string | null'
    """
    if isinstance(type_value, list):
        return " | ".join(type_value)
    return str(type_value)


def get_field_schema_by_path(schema: Dict[str, Any], field_path: str) -> Optional[Dict[str, Any]]:
    """Get the schema definition for a specific field path.

    Args:
        schema: JSON schema dictionary
        field_path: Dot-separated path to the field (e.g., 'address.street')

    Returns:
        Schema dictionary for the field, or None if not found

    Example:
        >>> field_schema = get_field_schema_by_path(schema, 'address.street')
        >>> print(field_schema)
        {'type': 'string', 'minLength': 1}
    """
    parts = field_path.split(".")
    current_schema = schema

    for part in parts:
        # Handle array items
        if part == "items":
            if "items" in current_schema:
                current_schema = current_schema["items"]
                continue
            else:
                return None

        # Navigate through properties
        if "properties" not in current_schema:
            return None

        if part not in current_schema["properties"]:
            return None

        current_schema = current_schema["properties"][part]

    return current_schema


def get_value_by_path(data: Any, field_path: str, default: Any = None) -> Any:
    """Get the value at a dot-separated path of nested dictionaries and lists, or
    ``default`` if there is none. In a list, a part is a position, counted from 0.

    Example:
        >>> get_value_by_path({"items": [{"name": "Pen"}]}, "items.0.name")
        'Pen'
    """
    for part in field_path.split("."):
        if isinstance(data, dict) and part in data:
            data = data[part]
        elif isinstance(data, list) and part.isdecimal() and int(part) < len(data):
            data = data[int(part)]
        else:
            return default
    return data


def extract_field_paths(schema: Dict[str, Any], prefix: str = "") -> Set[str]:
    """Recursively extract all field paths from a schema.

    Args:
        schema: JSON schema dictionary
        prefix: Current path prefix for nested fields

    Returns:
        Set of all field paths in the schema

    Example:
        >>> paths = extract_field_paths(schema)
        >>> print(paths)
        {'name', 'age', 'address.street', 'address.city'}
    """
    field_paths: Set[str] = set()

    if "properties" not in schema:
        return field_paths

    for field_name, field_schema in schema["properties"].items():
        field_path = build_field_path(prefix, field_name)
        field_paths.add(field_path)

        if isinstance(field_schema, dict):
            # Recursively process nested properties
            if "properties" in field_schema:
                nested_paths = extract_field_paths(field_schema, prefix=field_path)
                field_paths.update(nested_paths)

            # Process array items
            if "items" in field_schema and isinstance(field_schema["items"], dict):
                if "properties" in field_schema["items"]:
                    item_paths = extract_field_paths(
                        field_schema["items"], prefix=f"{field_path}.items"
                    )
                    field_paths.update(item_paths)

    return field_paths


def traverse_schema_properties(
    schema: Dict[str, Any], callback: Callable[[str, Dict[str, Any]], None], prefix: str = ""
) -> None:
    """Recursively traverse schema properties and invoke callback for each field.

    This is a generic traversal function that can be used to implement various
    schema analysis operations without duplicating the traversal logic.

    Args:
        schema: JSON schema dictionary
        callback: Function to call for each field, receives (field_path, field_schema)
        prefix: Current path prefix for nested fields

    Example:
        >>> def print_field(path, field_schema):
        ...     print(f"{path}: {field_schema.get('type')}")
        >>> traverse_schema_properties(schema, print_field)
        name: string
        age: number
        address.street: string
    """
    if "properties" not in schema:
        return

    for field_name, field_schema in schema["properties"].items():
        field_path = build_field_path(prefix, field_name)

        if isinstance(field_schema, dict):
            # Invoke callback for this field
            callback(field_path, field_schema)

            # Recursively process nested properties
            if "properties" in field_schema:
                traverse_schema_properties(field_schema, callback, prefix=field_path)

            # Process array items
            if "items" in field_schema and isinstance(field_schema["items"], dict):
                if "properties" in field_schema["items"]:
                    traverse_schema_properties(
                        field_schema["items"], callback, prefix=f"{field_path}.items"
                    )
