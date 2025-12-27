"""Model Metadata Curator component implementation.

This component enriches and curates metadata for AI models, ensuring
comprehensive and standardized model documentation.
"""

from typing import Any

from agent_framework.core import BaseLLMComponent, SchemaManager


class ModelMetadataCurator(BaseLLMComponent):
    """Curates and enriches metadata for AI models.

    The ModelMetadataCurator analyzes model information and generates
    comprehensive metadata including:
    - Model capabilities and limitations
    - Use case recommendations
    - Performance characteristics
    - Integration requirements

    Input Schema: model_metadata_curator_input_schema
    Output Schema: model_metadata_curator_output_schema

    Example:
        >>> from agent_framework.core import SchemaManager
        >>> schema_manager = SchemaManager("./agent_framework/schemas")
        >>> curator = ModelMetadataCurator(schema_manager, llm_client)
        >>>
        >>> input_data = {
        ...     "model_name": "gpt-4",
        ...     "provider": "openai",
        ...     "known_capabilities": ["text generation", "reasoning"]
        ... }
        >>>
        >>> result = curator.execute(input_data)
        >>> metadata = curator.get_execution_metadata()
    """

    def __init__(
        self,
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3,
        prompt_directory: str = "./agent_framework/prompts/"
    ):
        """Initialize the ModelMetadataCurator.

        Args:
            schema_manager: SchemaManager instance for validation
            llm_client: LLM client (OpenAI-compatible interface)
            max_retries: Maximum retry attempts (default: 3)
            prompt_directory: Path to prompts directory
        """
        super().__init__(
            component_name="model_metadata_curator",
            schema_manager=schema_manager,
            llm_client=llm_client,
            max_retries=max_retries,
            prompt_directory=prompt_directory
        )

    def get_input_schema_name(self) -> str:
        """Return the input schema name.

        Returns:
            "model_metadata_curator_input_schema"
        """
        return "model_metadata_curator_input_schema"

    def get_output_schema_name(self) -> str:
        """Return the output schema name.

        Returns:
            "model_metadata_curator_output_schema"
        """
        return "model_metadata_curator_output_schema"
