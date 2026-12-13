"""Model Metadata Curator component implementation.

This component enriches and curates metadata for AI models, ensuring
comprehensive and standardized model documentation.
"""

from typing import Any, Dict, Optional

from agent_framework.core import (
    ChatCompletionsClient,
    PrebuiltAgentComponent,
    PromptLoader,
    SchemaLoader,
)


class ModelMetadataCurator(PrebuiltAgentComponent):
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
        >>> curator = ModelMetadataCurator(llm_client)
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
        llm_client: ChatCompletionsClient,
        schema_loader: Optional[SchemaLoader] = None,
        prompt_loader: Optional[PromptLoader] = None,
        max_retries: int = 3,
        llm_parameters: Optional[Dict[str, Any]] = None,
    ):
        """Initialize the ModelMetadataCurator.

        Args:
            llm_client: LLM client (OpenAI-compatible interface)
            schema_loader: SchemaLoader instance for loading pre-built schemas
            prompt_loader: PromptLoader instance for loading pre-built prompts
            max_retries: Maximum retry attempts (default: 3)
            llm_parameters: LLM parameters for each request, including the
                ``"model"`` to call (required to execute)
        """
        super().__init__(
            component_name="model_metadata_curator",
            schema_loader=schema_loader,
            prompt_loader=prompt_loader,
            llm_client=llm_client,
            max_retries=max_retries,
            llm_parameters=llm_parameters,
        )
