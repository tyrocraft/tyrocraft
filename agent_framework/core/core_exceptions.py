"""Exceptions for LLM Component for agent-builder framework.

This module provides the exceptions for LLM Components.
"""
from typing import Any, Dict, List, Tuple, Optional


class InputValidationError(ValueError):
    """Raised when input data fails schema validation."""

    def __init__(self, errors: List[str], input_data: Dict[str, Any]):
        self.errors = errors
        self.input_data = input_data
        message = f"Input validation failed:\n" + "\n".join(f"  - {e}" for e in errors)
        super().__init__(message)


class OutputValidationError(ValueError):
    """Raised when output data fails schema validation after all retries."""

    def __init__(
        self,
        errors: List[str],
        output_data: Any,
        attempts: int,
        all_errors: List[List[str]]
    ):
        self.errors = errors
        self.output_data = output_data
        self.attempts = attempts
        self.all_errors = all_errors
        message = (
            f"Output validation failed after {attempts} attempts:\n"
            + "\n".join(f"  - {e}" for e in errors)
        )
        super().__init__(message)


class LLMError(RuntimeError):
    """Raised when LLM communication fails."""

    def __init__(self, message: str, original_error: Optional[Exception] = None):
        self.original_error = original_error
        super().__init__(message)
