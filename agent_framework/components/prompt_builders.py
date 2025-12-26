"""Prompt Builder components implementation.

This module contains all 7 prompt builder components that generate
production-ready prompts based on different prompt engineering methods.
"""

from typing import Any, Dict, Tuple

from agent_framework.core import BaseLLMComponent, SchemaManager
from agent_framework.core.prompt_loader import load_prompt


class BasePromptBuilder(BaseLLMComponent):
    """Base class for all prompt builders.

    Provides common functionality for prompt builders while allowing
    each builder to specify its own method-specific behavior.
    """

    def __init__(
        self,
        builder_name: str,
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3,
        prompt_directory: str = "./agent_framework/prompts/"
    ):
        """Initialize the prompt builder.

        Args:
            builder_name: Name of the specific builder (e.g., "rice", "create")
            schema_manager: SchemaManager instance for validation
            llm_client: LLM client (OpenAI-compatible interface)
            max_retries: Maximum retry attempts (default: 3)
            prompt_directory: Path to prompts directory
        """
        self.builder_name = builder_name
        super().__init__(
            component_name=f"{builder_name}_prompt_builder",
            schema_manager=schema_manager,
            llm_client=llm_client,
            max_retries=max_retries,
            prompt_directory=prompt_directory
        )

    def get_input_schema_name(self) -> str:
        """Return the input schema name.

        Returns:
            "universal_prompt_builder_input_schema"
        """
        return "universal_prompt_builder_input_schema"

    def get_output_schema_name(self) -> str:
        """Return the output schema name.

        Returns:
            Method-specific output schema name
        """
        return f"{self.builder_name}_output_schema"

    def prepare_prompt(self, input_data: Dict[str, Any]) -> Tuple[str, str]:
        """Prepare prompts for prompt building.

        Args:
            input_data: Validated input containing subtask specification and method recommendation

        Returns:
            Tuple of (system_prompt, user_prompt)
        """
        import json

        # Load system prompt (component_name is already set to "{builder_name}_prompt_builder")
        system_prompt = load_prompt(self.component_name, "system")

        # Create user prompt from input data
        user_prompt = f"""Please generate a production-ready {self.builder_name.upper()} prompt for the following task:

{json.dumps(input_data, indent=2)}

Provide your prompt in JSON format following the {self.builder_name.upper()} structure."""

        return system_prompt, user_prompt


class RicePromptBuilder(BasePromptBuilder):
    """RICE (Role, Instructions, Context, Examples) prompt builder.

    Best for: Structured extraction, transformation, classification tasks.

    Example:
        >>> from agent_framework.core import SchemaManager
        >>> schema_manager = SchemaManager("./agent_framework/schemas")
        >>> builder = RicePromptBuilder(schema_manager, llm_client)
        >>>
        >>> input_data = {
        ...     "subtask_specification": {...},
        ...     "method_recommendation": {"recommended_method": "rice"}
        ... }
        >>>
        >>> result = builder.execute(input_data)
    """

    def __init__(
        self,
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3,
        prompt_directory: str = "./agent_framework/prompts/"
    ):
        super().__init__("rice", schema_manager, llm_client, max_retries, prompt_directory)


class CreatePromptBuilder(BasePromptBuilder):
    """CREATE (Character, Request, Examples, Adjustments, Type, Extras) prompt builder.

    Best for: Complex generation, analysis, comprehensive outputs.

    Example:
        >>> builder = CreatePromptBuilder(schema_manager, llm_client)
        >>> result = builder.execute(input_data)
    """

    def __init__(
        self,
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3,
        prompt_directory: str = "./agent_framework/prompts/"
    ):
        super().__init__("create", schema_manager, llm_client, max_retries, prompt_directory)


class ChainOfThoughtPromptBuilder(BasePromptBuilder):
    """Chain-of-Thought prompt builder.

    Best for: Multi-step reasoning, logical deduction, transparent reasoning.

    Example:
        >>> builder = ChainOfThoughtPromptBuilder(schema_manager, llm_client)
        >>> result = builder.execute(input_data)
    """

    def __init__(
        self,
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3,
        prompt_directory: str = "./agent_framework/prompts/"
    ):
        super().__init__("chain_of_thought", schema_manager, llm_client, max_retries, prompt_directory)


class FewShotPromptBuilder(BasePromptBuilder):
    """Few-Shot prompt builder.

    Best for: Pattern matching, style replication, example-driven tasks.

    Example:
        >>> builder = FewShotPromptBuilder(schema_manager, llm_client)
        >>> result = builder.execute(input_data)
    """

    def __init__(
        self,
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3,
        prompt_directory: str = "./agent_framework/prompts/"
    ):
        super().__init__("few_shot", schema_manager, llm_client, max_retries, prompt_directory)


class RtfPromptBuilder(BasePromptBuilder):
    """RTF (Role, Task, Format) prompt builder.

    Best for: Straightforward tasks with clear requirements.

    Example:
        >>> builder = RtfPromptBuilder(schema_manager, llm_client)
        >>> result = builder.execute(input_data)
    """

    def __init__(
        self,
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3,
        prompt_directory: str = "./agent_framework/prompts/"
    ):
        super().__init__("rtf", schema_manager, llm_client, max_retries, prompt_directory)


class ZeroShotPromptBuilder(BasePromptBuilder):
    """Zero-Shot Direct prompt builder.

    Best for: Simple, common, self-explanatory tasks.

    Example:
        >>> builder = ZeroShotPromptBuilder(schema_manager, llm_client)
        >>> result = builder.execute(input_data)
    """

    def __init__(
        self,
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3,
        prompt_directory: str = "./agent_framework/prompts/"
    ):
        super().__init__("zero_shot", schema_manager, llm_client, max_retries, prompt_directory)


class ReactPromptBuilder(BasePromptBuilder):
    """ReAct (Reasoning + Acting) prompt builder.

    Best for: Tool-using agents, iterative problem-solving, multi-step tasks.

    Example:
        >>> builder = ReactPromptBuilder(schema_manager, llm_client)
        >>> result = builder.execute(input_data)
    """

    def __init__(
        self,
        schema_manager: SchemaManager,
        llm_client: Any,
        max_retries: int = 3,
        prompt_directory: str = "./agent_framework/prompts/"
    ):
        super().__init__("react", schema_manager, llm_client, max_retries, prompt_directory)
