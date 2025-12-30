"""Agent Framework - Core infrastructure for building LLM-based agents.

This framework provides validated, reliable components for building agent systems
with automatic validation, error handling, and retry logic.

Main Components:
- SchemaManager: JSON schema loading, resolution, and validation
- PromptLoader: Template-based prompt management
- BaseLLMComponent: Abstract base class for validated LLM components
- TaskDecomposer: Example component for task decomposition

Example:
    >>> from agent_framework.core import SchemaLoader, PromptLoader
    >>> from agent_framework.components import TaskDecomposer
    >>> from openai import OpenAI
    >>>
    >>> schema_loader = SchemaLoader()
    >>> prompt_loader = PromptLoader()
    >>> llm_client = OpenAI(base_url="http://localhost:1234/v1", api_key="not-needed")
    >>> decomposer = TaskDecomposer(schema_loader=schema_loader, prompt_loader=prompt_loader, llm_client=llm_client)
    >>>
    >>> result = decomposer.execute({
    ...     "task_description": "Analyze Q4 sales data"
    ... })
"""

__version__ = "0.1.0"

from .core import (
    SchemaLoader,
    PromptLoader,
    AgentComponent,
    InputValidationError,
    OutputValidationError,
    LLMError
)

__all__ = [
    "SchemaLoader",
    "PromptLoader",
    "AgentComponent",
    "InputValidationError",
    "OutputValidationError",
    "LLMError",
    "__version__"
]
