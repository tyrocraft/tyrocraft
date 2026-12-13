"""Agent Framework - Core infrastructure for building LLM-based agents.

This framework provides validated, reliable components for building agent systems
with automatic validation, error handling, and retry logic.

Main Components:
- SchemaLoader: JSON schema loading and resolution
- PromptLoader: Template-based prompt management
- AgentComponent: Runtime-configurable, validated LLM component
- PrebuiltAgentComponent: AgentComponent loading its schemas and prompts from files
- TaskDecomposer: Example component for task decomposition

Example:
    >>> from agent_framework.components import TaskDecomposer
    >>> from openai import OpenAI
    >>>
    >>> llm_client = OpenAI(base_url="http://localhost:1234/v1", api_key="not-needed")
    >>> decomposer = TaskDecomposer(
    ...     llm_client=llm_client,
    ...     llm_parameters={"model": "my-served-model"},
    ... )
    >>>
    >>> result = decomposer.execute({
    ...     "task_description": "Analyze Q4 sales data"
    ... })
"""

__version__ = "0.1.0"

from .core import (
    AgentComponent,
    InputValidationError,
    LLMError,
    OutputValidationError,
    PromptLoader,
    SchemaLoader,
)

__all__ = [
    "SchemaLoader",
    "PromptLoader",
    "AgentComponent",
    "InputValidationError",
    "OutputValidationError",
    "LLMError",
    "__version__",
]
