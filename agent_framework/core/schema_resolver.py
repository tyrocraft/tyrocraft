"""SchemaResolver: turns a workflow's schema and prompt sources into schemas and prompt text.

This module provides resolution of schema and prompt sources for workflow nodes.
"""

from pathlib import Path
from typing import Any, Dict, Optional, cast

from .availability import Available, apply_available
from .prompt_loader import PromptLoader
from .schema_loader import SchemaLoader
from .workflow_exceptions import WorkflowSchemaResolutionError


class SchemaResolver:
    """Resolves schema and prompt sources for workflow nodes.

    This class is responsible for:
    - Resolving inline schemas (already embedded in workflow)
    - Resolving file-based schemas (load from file path)
    - Resolving schema references ($ref pointers)
    - Resolving component-based prompts (from prebuilt components)
    - Resolving inline prompts (already embedded in workflow)
    - Resolving file-based prompts (load from file path)

    The resolver uses SchemaLoader and PromptLoader under the hood
    to perform the actual loading and $ref resolution.

    Attributes:
        schema_loader: SchemaLoader instance for loading schemas
        prompt_loader: PromptLoader instance for loading prompts

    Example:
        >>> resolver = SchemaResolver(schema_loader, prompt_loader)
        >>> schema = resolver.resolve_schema(schema_source, node_id)
        >>> prompt = resolver.resolve_prompt(prompt_source, node_id)
    """

    def __init__(
        self,
        schema_loader: Optional[SchemaLoader] = None,
        prompt_loader: Optional[PromptLoader] = None,
        schema_directory: Optional[str] = None,
        prompt_directory: Optional[str] = None,
    ):
        """Initialize the SchemaResolver.

        Args:
            schema_loader: Optional SchemaLoader instance. If not provided,
                a new instance will be created.
            prompt_loader: Optional PromptLoader instance. If not provided,
                a new instance will be created.
            schema_directory: Path to schema directory (used if schema_loader
                is not provided; defaults to the bundled schemas).
            prompt_directory: Path to prompt directory (used if prompt_loader
                is not provided; defaults to the bundled prompts).
        """
        self._schema_loader = schema_loader or SchemaLoader(schema_directory)
        self._prompt_loader = prompt_loader or PromptLoader(prompt_directory)
        #: The running workflow's available models and tools: each resolved schema's
        #: ``x-available`` markers become an ``enum`` of their IDs (None: unchanged)
        self.available: Optional[Available] = None

    @property
    def schema_loader(self) -> SchemaLoader:
        """The schema loader schemas are resolved with."""
        return self._schema_loader

    def get_workflow_node_property_schema(self, *path: str) -> Dict[str, Any]:
        """Get the resolved workflow-definition schema of a (nested) node property.

        Args:
            *path: Property names below a node, e.g. ("agent_component", "execution_config")
        Returns:
            The resolved JSON schema of that property
        Raises:
            FileNotFoundError: If the workflow definition schema is not available
            KeyError: If the property does not exist in the schema
        """
        schema = self._schema_loader.get_resolved_schema("workflow_definition_schema")
        current: Dict[str, Any] = schema["properties"]["nodes"]["items"]
        for name in path:
            current = current["properties"][name]
        return current

    def resolve_schema(
        self, schema_source: Dict[str, Any], node_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Resolve a schema source to a schema definition.

        Supports three source types:
        - inline: Schema is embedded directly in the workflow
        - file: Schema is loaded from a file path
        - reference: Schema is loaded using a $ref pointer

        Args:
            schema_source: Schema source definition with source_type and content
            node_id: Optional node ID for error messages
        Returns:
            Resolved schema definition, its ``x-available`` markers applied
            (see :attr:`available`)
        Raises:
            WorkflowSchemaResolutionError: If schema cannot be resolved

        Example:
            >>> schema_source = {
            ...     "source_type": "file",
            ...     "file_path": "my_schema.json"
            ... }
            >>> schema = resolver.resolve_schema(schema_source)
        """
        source_type = schema_source.get("source_type", "inline")
        try:
            if source_type == "inline":
                return apply_available(self._resolve_inline_schema(schema_source), self.available)
            elif source_type == "file":
                return apply_available(self._resolve_file_schema(schema_source), self.available)
            elif source_type == "reference":
                return apply_available(
                    self._resolve_reference_schema(schema_source), self.available
                )
            else:
                raise WorkflowSchemaResolutionError(
                    source_type=source_type,
                    source_path="unknown",
                    node_id=node_id,
                    original_error=ValueError(f"Unknown source type: {source_type}"),
                )
        except WorkflowSchemaResolutionError:
            raise
        except Exception as e:
            source_path = self._get_source_path(schema_source)
            raise WorkflowSchemaResolutionError(
                source_type=source_type,
                source_path=source_path,
                node_id=node_id,
                original_error=e,
            ) from e

    def _resolve_inline_schema(self, schema_source: Dict[str, Any]) -> Dict[str, Any]:
        """Resolve an inline schema source.

        Args:
            schema_source: Schema source with inline definition
        Returns:
            The inline schema
        """
        inline = schema_source.get("inline")
        if inline is None:
            raise ValueError("Inline schema source missing 'inline' field")
        if not isinstance(inline, dict):
            raise ValueError("Inline schema must be an object")
        return inline

    def _resolve_file_schema(self, schema_source: Dict[str, Any]) -> Dict[str, Any]:
        """Resolve a file-based schema source.

        Args:
            schema_source: Schema source with file_path
        Returns:
            Resolved schema from file
        """
        file_path = schema_source.get("file_path")
        if not file_path:
            raise ValueError("File schema source missing 'file_path' field")
        # Remove .json extension if present (SchemaLoader handles it)
        schema_name = file_path.replace(".json", "")
        # Use get_resolved_schema to also resolve any $ref in the schema
        return self._schema_loader.get_resolved_schema(schema_name)

    def _resolve_reference_schema(self, schema_source: Dict[str, Any]) -> Dict[str, Any]:
        """Resolve a reference-based schema source.

        Args:
            schema_source: Schema source with reference pointer
        Returns:
            Resolved schema from reference
        """
        reference = schema_source.get("reference")
        if not reference:
            raise ValueError("Reference schema source missing 'reference' field")
        # Reference format: "schema_name#/$defs/definition_name" or "schema_name"
        if "#" in reference:
            parts = reference.split("#", 1)
            schema_name = parts[0]
            pointer = parts[1]
            # Load the schema
            schema = self._schema_loader.get_resolved_schema(schema_name)
            # Navigate the pointer
            return self._navigate_pointer(schema, pointer)
        else:
            # Direct schema reference
            return self._schema_loader.get_resolved_schema(reference)

    def _navigate_pointer(self, schema: Dict[str, Any], pointer: str) -> Dict[str, Any]:
        """Navigate a JSON pointer within a schema.

        Args:
            schema: The root schema
            pointer: JSON pointer (e.g., "/$defs/my_definition")
        Returns:
            The referenced part of the schema
        """
        if not pointer or pointer == "/":
            return schema
        parts = pointer.strip("/").split("/")
        current = schema
        for part in parts:
            if isinstance(current, dict) and part in current:
                current = current[part]
            else:
                raise ValueError(f"Cannot navigate pointer '{pointer}': '{part}' not found")
        if not isinstance(current, dict):
            raise ValueError(f"Pointer '{pointer}' does not resolve to a schema object")
        return current

    def resolve_prompt(self, prompt_source: Dict[str, Any], node_id: Optional[str] = None) -> str:
        """Resolve a prompt source to a prompt string.

        Supports three source types:
        - inline: Prompt is embedded directly in the workflow
        - file: Prompt is loaded from a file path
        - component: Prompt is loaded from a prebuilt component

        Args:
            prompt_source: Prompt source definition with source_type and content
            node_id: Optional node ID for error messages
        Returns:
            Resolved prompt string
        Raises:
            WorkflowSchemaResolutionError: If prompt cannot be resolved
        Example:
            >>> prompt_source = {
            ...     "source_type": "component",
            ...     "component_name": "task_decomposer"
            ... }
            >>> prompt = resolver.resolve_prompt(prompt_source)
        """
        source_type = prompt_source.get("source_type", "inline")
        try:
            if source_type == "inline":
                return self._resolve_inline_prompt(prompt_source)
            elif source_type == "file":
                return self._resolve_file_prompt(prompt_source)
            elif source_type == "component":
                return self._resolve_component_prompt(prompt_source)
            else:
                raise WorkflowSchemaResolutionError(
                    source_type=source_type,
                    source_path="unknown",
                    node_id=node_id,
                    original_error=ValueError(f"Unknown source type: {source_type}"),
                )
        except WorkflowSchemaResolutionError:
            raise
        except Exception as e:
            source_path = self._get_prompt_source_path(prompt_source)
            raise WorkflowSchemaResolutionError(
                source_type=source_type,
                source_path=source_path,
                node_id=node_id,
                original_error=e,
            ) from e

    def _resolve_inline_prompt(self, prompt_source: Dict[str, Any]) -> str:
        """Resolve an inline prompt source.

        Args:
            prompt_source: Prompt source with inline definition
        Returns:
            The inline prompt string
        """
        inline = prompt_source.get("inline")
        if inline is None:
            raise ValueError("Inline prompt source missing 'inline' field")
        if not isinstance(inline, str):
            raise ValueError("Inline prompt must be a string")
        return inline

    def _resolve_file_prompt(self, prompt_source: Dict[str, Any]) -> str:
        """Resolve a file-based prompt source.

        Args:
            prompt_source: Prompt source with file_path
        Returns:
            Prompt string from file
        """
        file_path = prompt_source.get("file_path")
        if not file_path:
            raise ValueError("File prompt source missing 'file_path' field")
        # Parse component name and prompt type from path
        # Expected format: "component_name/prompt_type" or just "component_name"
        path = Path(file_path)
        # Remove extension if present
        prompt_type = path.stem
        # Get component name from parent directory
        if path.parent and str(path.parent) != ".":
            component_name = str(path.parent)
        else:
            component_name = prompt_type
            prompt_type = "system"
        return self._prompt_loader.load_prompt(component_name, prompt_type)

    def _resolve_component_prompt(self, prompt_source: Dict[str, Any]) -> str:
        """Resolve a component-based prompt source.

        Args:
            prompt_source: Prompt source with ``component`` (the schema field;
                ``component_name`` is accepted as a legacy alias)
        Returns:
            Prompt string from component
        """
        component_name = prompt_source.get("component") or prompt_source.get("component_name")
        if not component_name:
            raise ValueError("Component prompt source missing 'component' field")
        prompt_type = prompt_source.get("prompt_type", "system")
        return self._prompt_loader.load_prompt(component_name, prompt_type)

    def _get_source_path(self, schema_source: Dict[str, Any]) -> str:
        """Get a descriptive source path for error messages.

        Args:
            schema_source: Schema source definition
        Returns:
            Source path string
        """
        source_type = schema_source.get("source_type", "inline")
        if source_type == "inline":
            return "<inline>"
        elif source_type == "file":
            return cast("str", schema_source.get("file_path", "<unknown>"))
        elif source_type == "reference":
            return cast("str", schema_source.get("reference", "<unknown>"))
        return "<unknown>"

    def _get_prompt_source_path(self, prompt_source: Dict[str, Any]) -> str:
        """Get a descriptive source path for error messages.

        Args:
            prompt_source: Prompt source definition
        Returns:
            Source path string
        """
        source_type = prompt_source.get("source_type", "inline")
        if source_type == "inline":
            return "<inline>"
        elif source_type == "file":
            return cast("str", prompt_source.get("file_path", "<unknown>"))
        elif source_type == "component":
            return cast(
                "str",
                prompt_source.get("component") or prompt_source.get("component_name", "<unknown>"),
            )
        return "<unknown>"

    def resolve_agent_component_config(
        self, agent_component_config: Dict[str, Any], node_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Resolve all schemas and prompts in an agent_component configuration.

        Args:
            agent_component_config: The agent_component configuration from a node
            node_id: Optional node ID for error messages
        Returns:
            Configuration with resolved schemas and prompts
        Example:
            >>> resolved = resolver.resolve_agent_component_config(
            ...     agent_component_config=node["agent_component"],
            ...     node_id="step_1"
            ... )
        """
        resolved: Dict[str, Any] = {}
        # Resolve input schema
        if "input_schema" in agent_component_config:
            resolved["input_schema"] = self.resolve_schema(
                agent_component_config["input_schema"], node_id
            )
        # Resolve output schema
        if "output_schema" in agent_component_config:
            resolved["output_schema"] = self.resolve_schema(
                agent_component_config["output_schema"], node_id
            )
        # Resolve system prompt
        if "system_prompt" in agent_component_config:
            resolved["system_prompt"] = self.resolve_prompt(
                agent_component_config["system_prompt"], node_id
            )
        # Resolve correction prompt if present
        if "correction_prompt" in agent_component_config:
            resolved["correction_prompt"] = self.resolve_prompt(
                agent_component_config["correction_prompt"], node_id
            )
        # Copy other configuration fields directly
        for key in ["model_requirements", "execution_config", "max_retries"]:
            if key in agent_component_config:
                resolved[key] = agent_component_config[key]
        return resolved

    def resolve_workflow_schemas(self, workflow_definition: Dict[str, Any]) -> Dict[str, Any]:
        """Resolve workflow input/output schemas.

        Args:
            workflow_definition: The workflow definition
        Returns:
            Dictionary with resolved input and output schemas
        """
        resolved: Dict[str, Any] = {}
        # Resolve workflow input schema
        workflow_input = workflow_definition.get("workflow_input", {})
        if "schema" in workflow_input:
            resolved["input_schema"] = self.resolve_schema(
                workflow_input["schema"], node_id="workflow_input"
            )
        # Resolve workflow output schema
        workflow_output = workflow_definition.get("workflow_output", {})
        if "schema" in workflow_output:
            resolved["output_schema"] = self.resolve_schema(
                workflow_output["schema"], node_id="workflow_output"
            )
        return resolved
