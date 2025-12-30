"""Base LLM Component for agent-builder framework.

This module provides the abstract base class for all agent components,
implementing common patterns for validation, execution, and error handling.

DEPRECATED: This class is deprecated. Use PrebuiltLLMComponent instead.
"""

import json
import time
import warnings
from typing import Any, Dict, List, Tuple, Optional

from .schema_manager import SchemaManager
from .prompt_loader import load_prompt, render_prompt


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


class BaseLLMComponent:
    """Base class for all LLM-based agent components.

    .. deprecated::
        BaseLLMComponent is deprecated. Use PrebuiltLLMComponent instead.
        PrebuiltLLMComponent provides a simpler, convention-based approach
        with automatic schema and prompt loading.

    This class provides a consistent interface and execution pipeline for
    components that interact with LLMs. It handles:
    - Input validation against JSON schemas
    - Automatic prompt loading and formatting
    - LLM execution with error handling
    - Output validation with automatic retry and correction
    - Execution metadata tracking

    Design Philosophy - Convention over Configuration:
    Every component follows standard naming conventions, eliminating the need
    for component-specific logic:
    - Input schema: {component_name}_input_schema.json
    - Output schema: {component_name}_output_schema.json
    - System prompt: prompts/{component_name}/system.md
    - User prompt: Automatically formatted from validated input data

    Subclasses must implement:
    - get_input_schema_name(): Return input schema name
    - get_output_schema_name(): Return output schema name

    Subclasses may optionally override (advanced use cases only):
    - apply_custom_correction(): Implement programmatic correction logic

    Attributes:
        component_name: Name of the component (e.g., "task_decomposer")
        schema_manager: SchemaManager instance for validation
        llm_client: LLM client for making API calls
        max_retries: Maximum retry attempts for validation failures
        prompt_directory: Directory containing prompt files
        _last_execution_metadata: Metadata from most recent execution

    Example (standard implementation):
        >>> class MyComponent(BaseLLMComponent):
        ...     def get_input_schema_name(self) -> str:
        ...         return "my_component_input_schema"
        ...     def get_output_schema_name(self) -> str:
        ...         return "my_component_output_schema"
        >>>
        >>> # That's it! The component automatically:
        >>> # - Loads system prompt from prompts/my_component/system.md
        >>> # - Validates input against my_component_input_schema.json
        >>> # - Formats input as JSON for the user prompt
        >>> # - Validates output against my_component_output_schema.json
        >>>
        >>> component = MyComponent("my_component", schema_manager, llm_client)
        >>> result = component.execute({"key": "value"})

    Example (with custom correction - advanced):
        >>> class MyComponent(BaseLLMComponent):
        ...     def get_input_schema_name(self) -> str:
        ...         return "my_component_input_schema"
        ...     def get_output_schema_name(self) -> str:
        ...         return "my_component_output_schema"
        ...
        ...     def apply_custom_correction(self, invalid_output, errors, schema):
        ...         # Try programmatic fix before using LLM correction
        ...         if "missing required property: 'confidence'" in str(errors):
        ...             data = json.loads(invalid_output)
        ...             data["confidence"] = 0.5
        ...             return json.dumps(data)
        ...         return None  # Use default LLM-based correction
    """

    def __init__(
        self,
        component_name: str,
        llm_client: Any,
        schema_manager: Optional[SchemaManager] = None,
        max_retries: int = 3,
        prompt_directory: Optional[str] = None,
        llm_temperature: float = 0.7,
        llm_max_tokens: int = 4096,
        input_schema: Optional[Dict[str, Any]] = None,
        output_schema: Optional[Dict[str, Any]] = None,
        system_prompt: Optional[str] = None
    ):
        """Initialize the base component.

        Args:
            component_name: Unique name for this component
            llm_client: LLM client (must support OpenAI-compatible interface)
            schema_manager: Optional SchemaManager for validation (required if input_schema and output_schema not provided)
            max_retries: Maximum retry attempts (default: 3)
            prompt_directory: Optional path to prompts directory (required if system_prompt not provided)
            llm_temperature: Temperature for LLM calls (default: 0.7)
            llm_max_tokens: Max tokens for LLM responses (default: 4096)
            input_schema: Optional input schema dict (required if schema_manager not provided)
            output_schema: Optional output schema dict (required if schema_manager not provided)
            system_prompt: Optional system prompt string (required if prompt_directory not provided)

        Raises:
            ValueError: If neither schema_manager nor both input_schema and output_schema are provided,
                       or if neither prompt_directory nor system_prompt is provided
        """
        warnings.warn(
            "BaseLLMComponent is deprecated and will be removed in a future version. "
            "Use PrebuiltLLMComponent instead for a simpler, convention-based approach.",
            DeprecationWarning,
            stacklevel=2
        )
        self.component_name = component_name
        self.schema_manager = schema_manager
        self.llm_client = llm_client
        self.max_retries = max_retries
        self.prompt_directory = prompt_directory if prompt_directory is not None else "./prompts/"
        self.llm_temperature = llm_temperature
        self.llm_max_tokens = llm_max_tokens

        # Store provided schemas and prompt
        self._input_schema = input_schema
        self._output_schema = output_schema
        self._system_prompt = system_prompt

        # Validation: ensure we have either schema_manager or both schemas
        if schema_manager is None and (input_schema is None or output_schema is None):
            raise ValueError(
                "Either 'schema_manager' must be provided, or both 'input_schema' and 'output_schema' must be provided"
            )

        # Validation: ensure we have either prompt_directory or system_prompt
        if prompt_directory is None and system_prompt is None:
            raise ValueError(
                "Either 'prompt_directory' or 'system_prompt' must be provided"
            )

        self._last_execution_metadata: Dict[str, Any] = {}

    def get_input_schema_name(self) -> str:
        """Return the name of the input schema for this component.

        By default, generates schema name from component_name with '_input_schema' suffix.
        Subclasses can override this to provide custom schema names.

        Returns:
            Schema name (without .json extension)

        Example:
            >>> # Default behavior:
            >>> component = BaseLLMComponent("task_decomposer", llm_client, ...)
            >>> component.get_input_schema_name()  # Returns "task_decomposer_input_schema"
            >>>
            >>> # Or override for custom name:
            >>> def get_input_schema_name(self) -> str:
            ...     return "custom_input_schema"
        """
        return f"{self.component_name}_input_schema"

    def get_output_schema_name(self) -> str:
        """Return the name of the output schema for this component.

        By default, generates schema name from component_name with '_output_schema' suffix.
        Subclasses can override this to provide custom schema names.

        Returns:
            Schema name (without .json extension)

        Example:
            >>> # Default behavior:
            >>> component = BaseLLMComponent("task_decomposer", llm_client, ...)
            >>> component.get_output_schema_name()  # Returns "task_decomposer_output_schema"
            >>>
            >>> # Or override for custom name:
            >>> def get_output_schema_name(self) -> str:
            ...     return "custom_output_schema"
        """
        return f"{self.component_name}_output_schema"

    def prepare_prompt(self, input_data: Dict[str, Any]) -> Tuple[str, str]:
        """Prepare system and user prompts from input data.

        This method automatically:
        1. Loads the system prompt from prompts/{component_name}/system.md
        2. Formats the validated input data as JSON for the user prompt

        This method should NOT be overridden. All components follow the same
        convention-based approach. If you need custom prompt formatting, put
        the formatting logic in your system.md prompt file instead.

        Args:
            input_data: Validated input data dictionary

        Returns:
            Tuple of (system_prompt, user_prompt)
        """
        system_prompt = self._load_system_prompt()
        user_prompt = self._format_json_user_prompt(input_data)
        return system_prompt, user_prompt

    def validate_input(self, input_data: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Validate input data against component's input schema.

        Uses provided input_schema if available, otherwise loads from schema_manager.

        Args:
            input_data: Data to validate

        Returns:
            Tuple of (is_valid, error_messages)

        Example:
            >>> is_valid, errors = component.validate_input(data)
        """
        if self._input_schema is not None:
            return SchemaManager.validate_with_schema(input_data, self._input_schema)
        else:
            schema_name = self.get_input_schema_name()
            return self.schema_manager.validate(input_data, schema_name)

    def validate_output(self, output_data: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Validate output data against component's output schema.

        Uses provided output_schema if available, otherwise loads from schema_manager.

        Args:
            output_data: Data to validate

        Returns:
            Tuple of (is_valid, error_messages)

        Example:
            >>> is_valid, errors = component.validate_output(data)
        """
        if self._output_schema is not None:
            return SchemaManager.validate_with_schema(output_data, self._output_schema)
        else:
            schema_name = self.get_output_schema_name()
            return self.schema_manager.validate(output_data, schema_name)

    def execute(self, input_data: Dict[str, Any]) -> Dict[str, Any]:
        """Execute the component with full validation pipeline.

        This is the main entry point for component execution. It:
        1. Validates input data
        2. Prepares prompts
        3. Calls LLM
        4. Validates output
        5. Retries with correction if validation fails
        6. Returns validated output

        Args:
            input_data: Input data dictionary

        Returns:
            Validated output data dictionary

        Raises:
            InputValidationError: If input validation fails
            OutputValidationError: If output validation fails after all retries
            LLMError: If LLM communication fails

        Example:
            >>> result = component.execute({"task": "Analyze data"})
            >>> metadata = component.get_execution_metadata()
            >>> print(f"Confidence: {metadata['confidence']}")
        """
        start_time = time.time()

        # Initialize metadata
        self._last_execution_metadata = {
            "component": self.component_name,
            "attempts": 0,
            "confidence": 1.0,
            "validation_errors": [],
            "input_valid": False,
            "output_valid": False,
            "requires_human_review": False,
            "total_tokens": 0,
            "execution_time_ms": 0
        }

        # Step 1: Validate input (fail fast)
        is_valid, errors = self.validate_input(input_data)
        if not is_valid:
            self._last_execution_metadata["input_valid"] = False
            self._last_execution_metadata["validation_errors"] = errors
            raise InputValidationError(errors, input_data)

        self._last_execution_metadata["input_valid"] = True

        # Step 2: Prepare prompts
        system_prompt, user_prompt = self.prepare_prompt(input_data)

        # Step 3: Execute with retry loop
        all_validation_errors = []
        output_data = None

        for attempt in range(1, self.max_retries + 1):
            self._last_execution_metadata["attempts"] = attempt

            # Call LLM
            if attempt == 1:
                # First attempt: use component's prompt
                response = self._call_llm(system_prompt, user_prompt)
            else:
                # Retry: use correction prompt
                # Get schema for correction
                if self._output_schema is not None:
                    schema = self._output_schema
                else:
                    schema = self.schema_manager.get_resolved_schema(
                        self.get_output_schema_name()
                    )
                response = self._correct_invalid_output(
                    invalid_output=response,
                    validation_errors=errors,
                    schema=schema
                )

            # Parse response
            try:
                output_data = self._parse_llm_response(response)
            except (json.JSONDecodeError, ValueError) as e:
                errors = [f"Failed to parse LLM response as JSON: {e}"]
                all_validation_errors.append(errors)
                self._last_execution_metadata["validation_errors"].extend(errors)
                continue

            # Validate output
            is_valid, errors = self.validate_output(output_data)

            if is_valid:
                # Success!
                self._last_execution_metadata["output_valid"] = True
                self._last_execution_metadata["confidence"] = max(
                    0.0,
                    1.0 - (attempt - 1) * 0.2
                )
                break
            else:
                # Validation failed, record errors
                all_validation_errors.append(errors)
                self._last_execution_metadata["validation_errors"].extend(errors)

        # Check if we succeeded
        if not is_valid or output_data is None:
            self._last_execution_metadata["output_valid"] = False
            raise OutputValidationError(
                errors=errors if errors else ["Failed to generate valid output"],
                output_data=output_data,
                attempts=attempt,
                all_errors=all_validation_errors
            )

        # Update metadata
        confidence = self._last_execution_metadata["confidence"]
        self._last_execution_metadata["requires_human_review"] = confidence < 0.7
        self._last_execution_metadata["execution_time_ms"] = int(
            (time.time() - start_time) * 1000
        )

        return output_data

    def _call_llm(self, system_prompt: str, user_prompt: str) -> str:
        """Execute LLM call and return raw response.

        Args:
            system_prompt: System message content
            user_prompt: User message content

        Returns:
            Raw LLM response text

        Raises:
            LLMError: If LLM call fails
        """
        try:
            response = self.llm_client.chat.completions.create(
                model="default",  # Model should be configured in client
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt}
                ],
                temperature=self.llm_temperature,
                max_tokens=self.llm_max_tokens
            )

            # Extract response text
            response_text = response.choices[0].message.content

            # Update token count if available
            if hasattr(response, 'usage') and hasattr(response.usage, 'total_tokens'):
                self._last_execution_metadata["total_tokens"] += response.usage.total_tokens

            return response_text

        except Exception as e:
            raise LLMError(
                f"LLM call failed for component '{self.component_name}': {e}",
                original_error=e
            )

    def _parse_llm_response(self, response: str) -> Dict[str, Any]:
        """Parse LLM response into structured data.

        The default implementation expects JSON output. Subclasses can
        override this to support other formats.

        Args:
            response: Raw LLM response text

        Returns:
            Parsed data dictionary

        Raises:
            json.JSONDecodeError: If response is not valid JSON
            ValueError: If response format is invalid
        """
        # Try to extract JSON from markdown code blocks
        response = response.strip()

        # Remove markdown code fences if present
        if response.startswith("```"):
            lines = response.split("\n")
            # Remove first line (```json or ```)
            lines = lines[1:]
            # Remove last line if it's ```
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            response = "\n".join(lines)

        # Parse JSON
        try:
            data = json.loads(response)
        except json.JSONDecodeError as e:
            # Try to find JSON object in response
            start = response.find('{')
            end = response.rfind('}')
            if start >= 0 and end >= 0:
                json_str = response[start:end + 1]
                data = json.loads(json_str)
            else:
                raise

        if not isinstance(data, dict):
            raise ValueError(
                f"Expected JSON object (dict), got {type(data).__name__}"
            )

        return data

    def _correct_invalid_output(
        self,
        invalid_output: str,
        validation_errors: List[str],
        schema: Dict[str, Any]
    ) -> str:
        """Attempt to correct invalid output using transformer assistant.

        This method calls the LLM with a correction prompt that includes:
        - The invalid output
        - Validation errors
        - The target schema
        - Instructions to fix the issues

        Subclasses can customize correction by overriding:
        - get_correction_system_prompt(): Custom system prompt
        - get_correction_user_prompt(): Custom user prompt
        - apply_custom_correction(): Completely custom correction logic

        Args:
            invalid_output: The invalid LLM output
            validation_errors: List of validation error messages
            schema: Target schema dictionary

        Returns:
            Corrected LLM response (raw text)

        Raises:
            LLMError: If correction call fails
        """
        # Allow subclasses to implement custom correction logic
        custom_correction = self.apply_custom_correction(
            invalid_output, validation_errors, schema
        )
        if custom_correction is not None:
            return custom_correction

        # Build correction prompt (can be customized by subclasses)
        correction_system = self.get_correction_system_prompt()
        correction_user = self.get_correction_user_prompt(
            invalid_output, validation_errors, schema
        )

        # Call LLM for correction
        return self._call_llm(correction_system, correction_user)

    def get_correction_system_prompt(self) -> str:
        """Get the system prompt for output correction.

        Subclasses can override this to customize correction behavior.
        For example, a component might add domain-specific correction rules.

        Returns:
            System prompt for correction

        Example:
            >>> def get_correction_system_prompt(self) -> str:
            ...     base = super().get_correction_system_prompt()
            ...     return base + "\\n\\nSpecial rule: Always ensure dates are in ISO format."
        """
        return """You are a JSON correction assistant. Your task is to fix JSON output that failed schema validation.

You will receive:
1. Invalid JSON output
2. Validation errors
3. Target schema

Your job: Fix ONLY the validation errors while preserving all other data. Output ONLY valid JSON, no explanations."""

    def get_correction_user_prompt(
        self,
        invalid_output: str,
        validation_errors: List[str],
        schema: Dict[str, Any]
    ) -> str:
        """Get the user prompt for output correction.

        Subclasses can override this to customize how errors and schema
        are presented to the LLM during correction.

        Args:
            invalid_output: The invalid LLM output
            validation_errors: List of validation error messages
            schema: Target schema dictionary

        Returns:
            User prompt for correction

        Example:
            >>> def get_correction_user_prompt(self, invalid_output, errors, schema):
            ...     base = super().get_correction_user_prompt(invalid_output, errors, schema)
            ...     return f"PRIORITY: Fix required fields first.\\n\\n{base}"
        """
        error_list = self._format_validation_errors(validation_errors)
        schema_json = json.dumps(schema, indent=2)

        return f"""The following JSON output failed validation:

```json
{invalid_output}
```

Validation Errors:
{error_list}

Target Schema:
```json
{schema_json}
```

Please fix the validation errors and output the corrected JSON. Output ONLY the JSON object, nothing else."""

    def apply_custom_correction(
        self,
        invalid_output: str,
        validation_errors: List[str],
        schema: Dict[str, Any]
    ) -> Optional[str]:
        """Apply custom correction logic before using default correction.

        Subclasses can override this to implement specialized correction
        strategies. If this returns None, the default correction will be used.
        If it returns a string, that will be used as the corrected output.

        Args:
            invalid_output: The invalid LLM output
            validation_errors: List of validation error messages
            schema: Target schema dictionary

        Returns:
            Custom corrected output, or None to use default correction

        Example:
            >>> def apply_custom_correction(self, invalid_output, errors, schema):
            ...     # Try a simple fix for common errors
            ...     if "missing required property: 'confidence'" in str(errors):
            ...         try:
            ...             data = json.loads(invalid_output)
            ...             data['confidence'] = 0.5  # Add default confidence
            ...             return json.dumps(data)
            ...         except:
            ...             pass
            ...     return None  # Fall back to default correction
        """
        return None

    def _load_system_prompt(self) -> str:
        """Load system prompt for this component.

        Uses provided system_prompt if available, otherwise loads from prompts directory.
        Subclasses can override this for custom prompt loading.

        Returns:
            System prompt string

        Example:
            >>> def _load_system_prompt(self) -> str:
            ...     # Load custom prompt with fallback
            ...     try:
            ...         return load_prompt(self.component_name, "system_v2")
            ...     except:
            ...         return super()._load_system_prompt()
        """
        if self._system_prompt is not None:
            return self._system_prompt
        else:
            return load_prompt(self.component_name, "system")

    def _format_json_user_prompt(
        self,
        input_data: Dict[str, Any],
        instruction: Optional[str] = None
    ) -> str:
        """Format input data as JSON for user prompt.

        Helper method that creates a standard user prompt with JSON-formatted
        input data. Useful for components that just need to pass structured
        data to the LLM.

        Args:
            input_data: Input data to format
            instruction: Optional instruction text to include before JSON

        Returns:
            Formatted user prompt

        Example:
            >>> def prepare_prompt(self, input_data):
            ...     system = self._load_system_prompt()
            ...     user = self._format_json_user_prompt(
            ...         input_data,
            ...         instruction="Analyze the following data and provide insights:"
            ...     )
            ...     return system, user
        """
        json_data = json.dumps(input_data, indent=2)

        if instruction:
            return f"""{instruction}

```json
{json_data}
```

Please provide your response in valid JSON format."""
        else:
            return f"""Input data:

```json
{json_data}
```

Please provide your response in valid JSON format."""

    def _format_validation_errors(self, errors: List[str]) -> str:
        """Format validation errors as a readable list.

        Helper method to format validation errors consistently.
        Subclasses can override this to customize error formatting.

        Args:
            errors: List of validation error messages

        Returns:
            Formatted error string

        Example:
            >>> errors = ["Missing field 'name'", "Invalid type for 'age'"]
            >>> formatted = self._format_validation_errors(errors)
            >>> print(formatted)
            - Missing field 'name'
            - Invalid type for 'age'
        """
        return "\n".join(f"  - {e}" for e in errors)

    def get_execution_metadata(self) -> Dict[str, Any]:
        """Return metadata about the last execution.

        Returns:
            Dictionary containing:
                - component: Component name
                - attempts: Number of attempts made
                - confidence: Confidence score (0.0-1.0)
                - validation_errors: All validation errors encountered
                - input_valid: Whether input was valid
                - output_valid: Whether output was valid
                - requires_human_review: Whether human review is recommended
                - total_tokens: Total tokens used (if available)
                - execution_time_ms: Execution time in milliseconds

        Example:
            >>> result = component.execute(data)
            >>> metadata = component.get_execution_metadata()
            >>> if metadata["requires_human_review"]:
            ...     print("Low confidence, review recommended")
        """
        return self._last_execution_metadata.copy()
