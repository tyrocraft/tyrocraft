"""Core infrastructure for agent-builder framework.

This package provides the foundational components for building LLM-based agents:
- SchemaManager: Load, resolve, and validate JSON schemas (facade)
- SchemaLoader: Load JSON schemas from directory and resolve references
- SchemaValidator: Validate data and extract schema constraints
- SchemaComparator: Compare schemas to find shared elements
- SchemaGuidance: Generate human-readable schema guidance
- Prompt loading utilities: Load and render prompt templates
- BaseLLMComponent: Abstract base class for all agent components
- LLMComponent: Runtime-configurable LLM component
- PrebuiltLLMComponent: File-based LLM component with schema/prompt loading
- NoSQLEngine: Generic NoSQL database interface
- TinyDBEngine: TinyDB implementation of NoSQL engine
- ModelRegistry: Registry for storing and querying model metadata
"""

from .schema_loader import SchemaLoader
from .schema_validator import SchemaValidator
from .schema_comparator import SchemaComparator
from .schema_guidance import SchemaGuidance
from .core_exceptions import (
    InputValidationError,
    OutputValidationError,
    LLMError
)
from .agent_component import AgentComponent
from .prebuilt_agent_component import PrebuiltAgentComponent
from .nosql_engine import NoSQLEngine, TinyDBEngine
from .model_registry import ModelRegistry
from .prompt_loader import PromptLoader

__all__ = [
    'SchemaLoader',
    'SchemaValidator',
    'SchemaComparator',
    'SchemaGuidance',
    'AgentComponent',
    'PrebuiltAgentComponent',
    'InputValidationError',
    'OutputValidationError',
    'LLMError',
    'NoSQLEngine',
    'TinyDBEngine',
    'ModelRegistry',
    'PromptLoader'
]
