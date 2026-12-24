"""AgentComponent: one validated LLM call, with correction retries and optional tool calls.

This module provides a runtime-configurable LLM component for sending data to
an LLM and receiving validated responses. Unlike PrebuiltAgentComponent, this
class is designed for dynamic configuration without file-based schema/prompt loading.
"""

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Protocol, Union, cast

from .core_exceptions import InputValidationError, LLMError, OutputValidationError
from .effects import Effect, Steps, drive, drive_async
from .effects import call as call_maybe_async
from .llm_client import as_sync_client, create_async
from .schema_comparator import SchemaComparator
from .schema_guidance import SchemaGuidance
from .schema_validator import SchemaValidator, check_schema
from .workflow_exceptions import WorkflowCancelledError

#: Added to the instruction when the component may call tools
# Starts the error of an unusable response that the token limit cut off
CUT_OFF_ERROR = "LLM response cut off by the token limit"
# How the error of an empty derived field starts (the field follows)
DERIVED_FIELD_ERROR = "Derived field '"

TOOL_INSTRUCTION = (
    "\n\n## Tools\n\nYou can call the provided tools to look things up or act before you "
    "answer (at most {budget} tool calls). When you have what you need, answer with the "
    "final JSON object and no further tool calls."
)
#: Sent when the tool budget is used up
TOOL_BUDGET_EXHAUSTED = (
    "You have used all your tool calls. Answer now with the final JSON object, "
    "based on what you have found."
)


class ChatCompletionsClient(Protocol):
    """An LLM client with the OpenAI SDK's ``chat.completions.create`` interface.

    ``openai.OpenAI``, ``openai.AzureOpenAI`` and wrappers around them (retries,
    caching, tracing) or test doubles all qualify; see validate_llm_client.
    """

    @property
    def chat(self) -> Any: ...


def validate_llm_client(llm_client: Any) -> None:
    """Check that ``llm_client.chat.completions.create`` is callable.

    Raises:
        TypeError: If it is not
    """
    create = getattr(
        getattr(getattr(llm_client, "chat", None), "completions", None), "create", None
    )
    if not callable(create):
        raise TypeError(
            f"Invalid llm_client: {type(llm_client).__name__}. Must provide a callable "
            "chat.completions.create compatible with the OpenAI SDK (e.g. openai.OpenAI)."
        )


class Toolbox(Protocol):
    """The tools an AgentComponent may call (see mcp_tools.NodeToolbox)."""

    max_tool_calls: int
    calls_used: int

    @property
    def openai_tools(self) -> List[Dict[str, Any]]: ...

    @property
    def remaining(self) -> int: ...

    def call(self, function_name: str, raw_arguments: Optional[str]) -> str: ...


def _tool_call(toolbox: Toolbox, function_name: str, raw_arguments: Optional[str]) -> Effect:
    """A tool call: awaited through the toolbox's ``call_async``, if it has one."""
    call_async = getattr(toolbox, "call_async", None)
    return Effect(
        lambda: toolbox.call(function_name, raw_arguments),
        (lambda: call_maybe_async(call_async, function_name, raw_arguments))
        if call_async
        else None,
    )


@dataclass
class ExecutionMetadata:
    attempts: int = 0
    confidence: float = 1.0
    validation_errors: list = field(default_factory=list)
    input_valid: bool = False
    output_valid: bool = False
    requires_human_review: bool = False
    total_tokens: int = 0
    execution_time_ms: float = 0
    tool_calls: int = 0
    # The last request: validation errors of the response before, which its prompt
    # quoted (attempt 2+), and those of its response (empty when it was valid)
    correction_errors: list = field(default_factory=list)
    response_errors: list = field(default_factory=list)


def schema_guidance(schema: Dict[str, Any], level: str) -> str:
    """Schema guidance for an output schema at a level ("simple", "enhanced", "full")."""
    generator = SchemaGuidance(schema)
    guides = {
        "simple": generator.generate_simple_guide,
        "enhanced": generator.generate_enhanced_guide,
        "full": generator.generate_full_guide,
    }
    if level not in guides:
        raise ValueError(f"Invalid guidance level: {level}")
    return guides[level]()


def instruction_prompt(
    system_prompt: str,
    output_schema: Dict[str, Any],
    input_json: str,
    guidance_level: str = "simple",
) -> str:
    """The instruction an AgentComponent sends: system prompt, schema guidance, input.

    Args:
        system_prompt: The complete system prompt
        output_schema: The resolved output JSON Schema
        input_json: The input data as indented JSON
        guidance_level: Schema guidance level ("simple", "enhanced", "full")

    Returns:
        The instruction prompt
    """
    guidance = schema_guidance(output_schema, guidance_level)

    return f"""{system_prompt}

## Output Schema Requirements

{guidance}

## Input Data

```json
{input_json}
```

Please provide your response in valid JSON format matching the output schema."""


class AgentComponent:
    """Runtime-configurable LLM component for validated LLM interactions.

    This class handles sending data to an LLM with comprehensive validation
    and automatic retry with progressive guidance. It is designed for dynamic
    configuration without file-based schema/prompt loading.

    Key Features:
    - Runtime schema and prompt configuration
    - Multi-step validation of inputs and outputs
    - Progressive retry strategy with escalating schema guidance
    - Derived field validation using SchemaComparator
    - Strict response structure enforcement

    Validation Pipeline:
    1. Validate input schema (using SchemaValidator)
    2. Validate output schema (using SchemaValidator)
    3. Validate input data against input schema
    4. Build instruction prompt with schema guidance
    5. Send to LLM with strict response structure
    6. Validate LLM response:
       - Validate against output schema (includes missing required fields)
       - Check derived fields have correct values

    Retry Strategy:
    - 1st attempt: Simple schema guide
    - 2nd attempt: Enhanced schema guide + validation errors
    - 3rd attempt: Full schema guide + validation errors
    - 4th+ attempts: Full schema guide + custom correction prompt

    Attributes:
        input_schema: Input JSON schema dictionary
        output_schema: Output JSON schema dictionary
        system_prompt: Base system prompt string
        llm_client: LLM client instance (OpenAI-compatible interface)
        llm_parameters: Dictionary of LLM parameters (temperature, max_tokens, etc.)
        max_retries: Maximum retry attempts (default: 3)
        custom_correction_prompt: Optional custom correction prompt

    Example:
        >>> component = AgentComponent(
        ...     input_schema={"type": "object", "properties": {"task": {"type": "string"}}},
        ...     output_schema={"type": "object", "properties": {"result": {"type": "string"}}},
        ...     system_prompt="You are a helpful assistant.",
        ...     llm_client=client,
        ...     llm_parameters={"temperature": 0.7, "max_tokens": 1000}
        ... )
        >>> result = component.execute({"task": "Analyze this"})
    """

    def __init__(
        self,
        input_schema: Dict[str, Any],
        output_schema: Dict[str, Any],
        system_prompt: str,
        llm_client: ChatCompletionsClient,
        llm_parameters: Optional[Dict[str, Any]] = None,
        max_retries: int = 4,
        custom_correction_prompt: Optional[str] = None,
        toolbox: Optional[Toolbox] = None,
        deadline: Union[None, float, Callable[[], Optional[float]]] = None,
    ):
        """Initialize the AgentComponent.

        Args:
            input_schema: Input JSON schema dictionary
            output_schema: Output JSON schema dictionary
            system_prompt: System prompt string
            llm_client: LLM client (must support OpenAI-compatible interface)
            llm_parameters: Optional LLM parameters (temperature, max_tokens, etc.)
            max_retries: Maximum retry attempts (default: 4)
            custom_correction_prompt: Optional custom correction prompt
            toolbox: Optional tools the LLM may call before it answers (native
                ``tools`` API). Tool results and errors go back to the model; the
                budget (``toolbox.max_tool_calls``) is shared by all attempts.
            deadline: Optional time (``time.time()``) by which execution must end,
                or a function returning it (read before each request, e.g. a
                deadline that moves while the run waits for a tool approval).
                Every LLM request gets the time left as its ``timeout``; a request
                that would start after it fails with LLMError.

        Raises:
            TypeError: If llm_client lacks a callable chat.completions.create
            AssertionError: If parameters are not valid and class is not instanciable
            ValueError: If schemas are invalid or required parameters are missing
        """
        llm_client = as_sync_client(llm_client)
        validate_llm_client(llm_client)
        if not isinstance(input_schema, dict):
            raise AssertionError(f"Invalid input_schema: {type(input_schema)}. Must be dict-type.")
        if not isinstance(output_schema, dict):
            raise AssertionError(
                f"Invalid output_schema: {type(output_schema)}. Must be dict-type."
            )
        if not isinstance(system_prompt, str):
            raise AssertionError(f"Invalid system_prompt: {type(system_prompt)}. Must be str-type.")
        if not isinstance(max_retries, int):
            raise AssertionError(f"Invalid max_retries: {type(max_retries)}. Must be int-type.")
        if llm_parameters is not None and not isinstance(llm_parameters, dict):
            raise AssertionError(
                f"Invalid llm_parameters: {type(llm_parameters)}. Must be dict-type."
            )
        if custom_correction_prompt is not None and not isinstance(custom_correction_prompt, str):
            raise AssertionError(
                f"Invalid custom_correction_prompt: {type(custom_correction_prompt)}. Must be str-type."
            )

        self.input_schema = input_schema
        self.output_schema = output_schema
        self.system_prompt = system_prompt
        self.llm_client = llm_client
        self.llm_parameters = llm_parameters or {}
        self.max_retries = max_retries
        self.custom_correction_prompt = custom_correction_prompt
        self.toolbox = toolbox
        self.deadline = deadline

        # Validate that schemas are provided
        if not input_schema or not output_schema:
            raise ValueError("Both input_schema and output_schema must be provided")

        if not system_prompt:
            raise ValueError("system_prompt must be provided")

        if llm_client is None:
            raise ValueError("llm_client must be provided")

        # Validate schemas
        self._validate_input_schema()
        self._validate_output_schema()

        # Initialize schema utilities
        self._validator = SchemaValidator()
        self._comparator = SchemaComparator()

        # Execution metadata
        self._last_execution_metadata: ExecutionMetadata = ExecutionMetadata()
        # The API rejected the strict response format: requests go without it
        self._strict_rejected = False
        # The last response ended at the token limit (finish_reason "length")
        self._cut_off = False

    def _validate_input_schema(self) -> None:
        """Validate that input schema is a valid JSON schema.

        Raises:
            ValueError: If input schema is invalid
        """
        from jsonschema.exceptions import SchemaError

        try:
            check_schema(self.input_schema)
        except SchemaError as e:
            raise ValueError(f"Invalid input schema: {e}") from e

    def _validate_output_schema(self) -> None:
        """Validate that output schema is a valid JSON schema.

        Raises:
            ValueError: If output schema is invalid
        """
        from jsonschema.exceptions import SchemaError

        try:
            check_schema(self.output_schema)
        except SchemaError as e:
            raise ValueError(f"Invalid output schema: {e}") from e

    def validate_input_data(self, input_data: Dict[str, Any]) -> tuple[bool, List[str]]:
        """Validate input data against input schema.

        Args:
            input_data: Data to validate

        Returns:
            Tuple of (is_valid, error_messages)
        """
        return self._validator.validate(input_data, self.input_schema)

    def _build_instruction_prompt(
        self,
        input_data: Dict[str, Any],
        guidance_level: str = "simple",
        errors: Optional[List[str]] = None,
    ) -> str:
        """Build instruction prompt from system prompt and schema guidance.

        Args:
            input_data: Validated input data
            guidance_level: Schema guidance level ("simple", "enhanced", "full")
            errors: Validation errors of the previous response, on a retry

        Returns:
            Complete instruction prompt string
        """
        instruction = instruction_prompt(
            self.system_prompt, self.output_schema, json.dumps(input_data, indent=2), guidance_level
        )
        if not errors:
            return instruction
        error_list = "\n".join(f"  - {e}" for e in errors)
        return (
            f"{instruction}\n\n## Validation Errors\n\n"
            f"Your previous response was rejected. Avoid these errors:\n\n{error_list}"
        )

    def _generate_schema_guidance(self, level: str) -> str:
        """Generate schema guidance at the specified level.

        Args:
            level: Guidance level ("simple", "enhanced", "full")

        Returns:
            Schema guidance string
        """
        return schema_guidance(self.output_schema, level)

    def _call_llm(self, instruction: str, use_strict_schema: bool = True) -> str:
        """Call LLM and return raw response.

        With a toolbox, runs the tool-calling loop (see ``_llm_steps``).

        Args:
            instruction: Complete instruction prompt
            use_strict_schema: Whether to use strict response structure

        Returns:
            Raw LLM response text

        Raises:
            LLMError: If LLM call fails
        """
        return drive(self._llm_steps(instruction, use_strict_schema))

    def _llm_steps(self, instruction: str, use_strict_schema: bool) -> "Steps[str]":
        """The steps of one LLM call (see ``_call_llm``); with a toolbox, of the
        tool-calling loop (``_tool_steps``)."""
        if self.toolbox is not None:
            return (yield from self._tool_steps(instruction, use_strict_schema))
        message = yield self._request([{"role": "user", "content": instruction}], use_strict_schema)
        # None e.g. if the model's thinking used up max_tokens
        return cast("str", message.content or "")

    def _request(
        self,
        messages: List[Dict[str, Any]],
        use_strict_schema: bool,
        **extra: Any,
    ) -> Effect:
        """One chat completion request; its result is the response message.

        Raises:
            LLMError: If no model is set (``llm_parameters["model"]``), the
                deadline has passed (both at once) or the request fails (e.g.
                times out)
        """
        model = self.llm_parameters.get("model")
        if not model:
            raise LLMError(
                "No model chosen: set llm_parameters['model'] or, in a workflow, the "
                "node's model_requirements.selected_model or "
                "WorkflowEngine(default_model=...)"
            )
        deadline = self.deadline() if callable(self.deadline) else self.deadline
        if deadline is not None:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise LLMError("LLM call not started: the time limit is used up")
            extra["timeout"] = remaining
        request_params = {
            "model": model,
            "messages": messages,
            **{k: v for k, v in self.llm_parameters.items() if k != "model"},
            **extra,
        }
        if use_strict_schema and not self._strict_rejected:
            request_params["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "response",
                    "strict": True,
                    "schema": self.output_schema,
                },
            }

        def send() -> Any:
            try:
                try:
                    response = self.llm_client.chat.completions.create(**request_params)
                except Exception as e:
                    if not self._rejects_schema(e, request_params):
                        raise
                    response = self.llm_client.chat.completions.create(
                        **self._without_schema(request_params)
                    )
            except WorkflowCancelledError:  # the run was cancelled: the request was aborted
                raise
            except Exception as e:
                raise LLMError(f"LLM call failed: {e}", original_error=e) from e
            return self._message(response)

        async def send_async() -> Any:
            try:
                try:
                    response = await create_async(self.llm_client, **request_params)
                except Exception as e:
                    if not self._rejects_schema(e, request_params):
                        raise
                    response = await create_async(
                        self.llm_client, **self._without_schema(request_params)
                    )
            except WorkflowCancelledError:
                raise
            except Exception as e:
                raise LLMError(f"LLM call failed: {e}", original_error=e) from e
            return self._message(response)

        return Effect(send, send_async)

    def _rejects_schema(self, error: Exception, request_params: Dict[str, Any]) -> bool:
        """Whether the API rejected (HTTP 400) a request with a strict response
        format: some servers cannot enforce every JSON Schema keyword (e.g.
        ``uniqueItems``) in their output grammar. The output is validated against
        the full schema locally either way, so the request is sent again without
        it, as are this component's later requests (see ``_strict_rejected``)."""
        if "response_format" not in request_params:
            return False
        if isinstance(error, WorkflowCancelledError) or getattr(error, "status_code", None) != 400:
            return False
        self._strict_rejected = True
        return True

    @staticmethod
    def _without_schema(request_params: Dict[str, Any]) -> Dict[str, Any]:
        """The request without its strict response format."""
        return {k: v for k, v in request_params.items() if k != "response_format"}

    def _message(self, response: Any) -> Any:
        """The response's message; its tokens are counted."""
        usage = getattr(response, "usage", None)
        total_tokens = getattr(usage, "total_tokens", None)
        if isinstance(total_tokens, int):
            self._last_execution_metadata.total_tokens += total_tokens
        try:
            choice = response.choices[0]
            self._cut_off = getattr(choice, "finish_reason", None) == "length"
            return choice.message
        except Exception as e:
            raise LLMError(f"LLM call failed: {e}", original_error=e) from e

    def _cut_off_errors(self) -> List[str]:
        """The error of an unusable response if the token limit cut it off, else none."""
        if not self._cut_off:
            return []
        limit = self.llm_parameters.get("max_tokens", "not set")
        return [f"{CUT_OFF_ERROR} (finish_reason: length, max_tokens: {limit})"]

    def _tool_steps(self, instruction: str, use_strict_schema: bool) -> "Steps[str]":
        """Let the model call tools until it answers, within the tool budget.

        While calls are left, the model gets the tools and no response format
        (structured output would keep it from calling tools); every requested
        call runs and its result, or error, goes back to the model. Once the
        budget is used up, the model is asked for its final answer with tools
        disabled (and the strict response format, if requested). The answer is
        then parsed and validated like any other response.

        Raises:
            LLMError: If an LLM call fails
            ToolConnectionError: If an MCP server connection fails
        """
        toolbox = self.toolbox
        assert toolbox is not None
        messages: List[Dict[str, Any]] = [
            {
                "role": "user",
                "content": instruction + TOOL_INSTRUCTION.format(budget=toolbox.remaining),
            }
        ]
        while True:
            final = toolbox.remaining == 0
            if final and messages[-1]["role"] == "tool":
                messages.append({"role": "user", "content": TOOL_BUDGET_EXHAUSTED})
            message = yield self._request(
                messages,
                use_strict_schema and final,
                tools=toolbox.openai_tools,
                tool_choice="none" if final else "auto",
            )
            tool_calls = getattr(message, "tool_calls", None) or []
            if final or not tool_calls:
                return cast("str", message.content or "")

            messages.append(
                {
                    "role": "assistant",
                    "content": message.content,
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.function.name,
                                "arguments": call.function.arguments,
                            },
                        }
                        for call in tool_calls
                    ],
                }
            )
            for call in tool_calls:
                if toolbox.remaining == 0:
                    content = "Error: the tool budget is used up; this call was not run."
                else:
                    content = yield _tool_call(toolbox, call.function.name, call.function.arguments)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": content})
            self._last_execution_metadata.tool_calls = toolbox.calls_used

    @staticmethod
    def _parse_llm_response(response: str) -> Dict[str, Any]:
        """Parse LLM response into structured data.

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
        except json.JSONDecodeError:
            # Try to find JSON object in response
            start = response.find("{")
            end = response.rfind("}")
            if start >= 0 and end >= 0:
                json_str = response[start : end + 1]
                data = json.loads(json_str)
            else:
                raise

        if not isinstance(data, dict):
            raise ValueError(f"Expected JSON object (dict), got {type(data).__name__}")

        return data

    def _validate_output_data(self, output_data: Dict[str, Any]) -> tuple[bool, List[str]]:
        """Validate output data with multi-step validation.

        Validation steps:
        1. Validate against output schema (this also reports missing required fields)
        2. Check derived fields have correct values

        Args:
            output_data: Output data to validate

        Returns:
            Tuple of (is_valid, error_messages)
        """
        all_errors = []

        # Step 1: Validate against output schema
        is_valid, schema_errors = self._validator.validate(output_data, self.output_schema)
        if not is_valid:
            all_errors.extend(schema_errors)

        # Step 2: Check derived fields (fields in output but not in input)
        derived_fields = self._comparator.find_derived_fields(self.input_schema, self.output_schema)

        # Validate that derived fields have values (not just None/empty),
        # unless the field's schema explicitly allows null
        for field_path, field_schema in derived_fields.items():
            if self._field_exists_in_data(output_data, field_path):
                field_value = self._get_field_value(output_data, field_path)
                if field_value is None and self._schema_allows_null(field_schema):
                    continue
                if field_value is None or field_value == "":
                    all_errors.append(f"{DERIVED_FIELD_ERROR}{field_path}' has empty value")

        is_valid = len(all_errors) == 0
        return is_valid, all_errors

    @staticmethod
    def _schema_allows_null(field_schema: Any) -> bool:
        """Whether a field schema permits null (type "null" or a type list containing it)."""
        if not isinstance(field_schema, dict):
            return False
        field_type = field_schema.get("type")
        if isinstance(field_type, list):
            return "null" in field_type
        return field_type == "null" or ("const" in field_schema and field_schema["const"] is None)

    @staticmethod
    def _field_exists_in_data(data: Dict[str, Any], field_path: str) -> bool:
        """Check if a field exists in data by path.

        Args:
            data: Data dictionary
            field_path: Dot-separated field path

        Returns:
            True if field exists, False otherwise
        """
        parts = field_path.split(".")
        current = data

        for part in parts:
            if not isinstance(current, dict) or part not in current:
                return False
            current = current[part]

        return True

    @staticmethod
    def _get_field_value(data: Dict[str, Any], field_path: str) -> Any:
        """Get field value from data by path.

        Args:
            data: Data dictionary
            field_path: Dot-separated field path

        Returns:
            Field value, or None if not found
        """
        parts = field_path.split(".")
        current = data

        for part in parts:
            if not isinstance(current, dict) or part not in current:
                return None
            current = current[part]

        return current

    def _build_correction_prompt(
        self, invalid_output: str, validation_errors: List[str], attempt: int
    ) -> str:
        """Build correction prompt for retry.

        Args:
            invalid_output: The invalid LLM output
            validation_errors: List of validation errors
            attempt: Current attempt number

        Returns:
            Correction prompt string
        """
        # Use custom correction prompt if provided and this is 3rd+ retry
        if attempt >= 3 and self.custom_correction_prompt:
            correction_context = self.custom_correction_prompt
        else:
            # Use default fallback correction prompt
            correction_context = """The previous response failed validation. Please carefully review the validation errors and the schema requirements, then provide a corrected response."""

        # Generate full schema guidance for correction
        guidance = self._generate_schema_guidance("full")

        # Format validation errors
        error_list = "\n".join(f"  - {e}" for e in validation_errors)

        correction_prompt = f"""{self.system_prompt}

## Correction Required

{correction_context}

## Output Schema Requirements

{guidance}

## Previous Invalid Response

```json
{invalid_output}
```

## Validation Errors

{error_list}

Please provide a corrected response in valid JSON format that addresses all validation errors."""

        return correction_prompt

    def execute(self, input_data: Dict[str, Any]) -> Dict[str, Any]:
        """Execute the component with full validation pipeline.

        This is the main entry point for component execution. It:
        1. Validates input data
        2. Builds instruction prompt with schema guidance
        3. Calls LLM with strict response structure
        4. Validates output with multi-step validation
        5. Retries with progressive guidance if validation fails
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
            >>> print(f"Confidence: {metadata.confidence}")
        """
        return drive(self._execution(input_data))

    async def execute_async(self, input_data: Dict[str, Any]) -> Dict[str, Any]:
        """:meth:`execute`, awaiting the LLM requests and tool calls (see
        ``llm_client.create_async``); cancelling the awaiting task cancels them."""
        return await drive_async(self._execution(input_data))

    def _execution(self, input_data: Dict[str, Any]) -> "Steps[Dict[str, Any]]":
        """The steps of :meth:`execute`."""
        start_time = time.time()

        # Step 1: Validate input data (fail fast)
        is_valid, errors = self.validate_input_data(input_data)
        if not is_valid:
            self._last_execution_metadata.input_valid = False
            self._last_execution_metadata.validation_errors = errors
            raise InputValidationError(errors, input_data)

        self._last_execution_metadata.input_valid = True

        # Step 2: Execute with retry loop
        all_validation_errors = []
        output_data = None
        response_text = None

        for attempt in range(1, self.max_retries + 1):
            self._last_execution_metadata.attempts = attempt
            self._last_execution_metadata.correction_errors = list(errors) if attempt > 1 else []
            self._last_execution_metadata.response_errors = []

            # Build prompt based on attempt
            if attempt == 1:
                # 1st attempt: Simple schema guide
                instruction = self._build_instruction_prompt(input_data, "simple")
                response_text = yield from self._llm_steps(instruction, True)
            elif attempt == 2:
                # 2nd attempt: Enhanced schema guide
                instruction = self._build_instruction_prompt(input_data, "enhanced", errors)
                response_text = yield from self._llm_steps(instruction, True)
            elif attempt == 3:
                # 3rd attempt: Full schema guide
                instruction = self._build_instruction_prompt(input_data, "full", errors)
                response_text = yield from self._llm_steps(instruction, True)
            else:
                # 4th+ attempt: Correction with custom prompt
                instruction = self._build_correction_prompt(response_text or "", errors, attempt)
                response_text = yield from self._llm_steps(instruction, True)

            # Parse response
            try:
                output_data = self._parse_llm_response(response_text)
            except (json.JSONDecodeError, ValueError) as e:
                errors = self._cut_off_errors() or [f"Failed to parse LLM response as JSON: {e}"]
                self._last_execution_metadata.response_errors = errors
                all_validation_errors.append(errors)
                self._last_execution_metadata.validation_errors.extend(errors)
                continue

            # Validate output with multi-step validation
            is_valid, errors = self._validate_output_data(output_data)
            if not is_valid:
                errors = self._cut_off_errors() + errors
            self._last_execution_metadata.response_errors = list(errors)

            if is_valid:
                # Success!
                self._last_execution_metadata.output_valid = True
                self._last_execution_metadata.confidence = max(0.0, 1.0 - (attempt - 1) * 0.2)
                break
            else:
                # Validation failed, record errors
                all_validation_errors.append(errors)
                self._last_execution_metadata.validation_errors.extend(errors)

        # Check if we succeeded
        if not is_valid or output_data is None:
            self._last_execution_metadata.output_valid = False
            raise OutputValidationError(
                errors=errors if errors else ["Failed to generate valid output"],
                output_data=output_data,
                attempts=self._last_execution_metadata.attempts,
                all_errors=all_validation_errors,
            )

        # Update metadata
        confidence = self._last_execution_metadata.confidence
        self._last_execution_metadata.requires_human_review = confidence < 0.7
        self._last_execution_metadata.execution_time_ms = int((time.time() - start_time) * 1000)

        return output_data

    def get_execution_metadata(self) -> ExecutionMetadata:
        """Return metadata about the last execution.

        Returns:
            ExecutionMetadata dataclass with the attributes:
                - attempts: Number of attempts made
                - confidence: Confidence score (0.0-1.0)
                - validation_errors: All validation errors encountered
                - input_valid: Whether input was valid
                - output_valid: Whether output was valid
                - requires_human_review: Whether human review is recommended
                - total_tokens: Total tokens used (if available)
                - execution_time_ms: Execution time in milliseconds
                - tool_calls: Number of tool calls made
                - correction_errors: Validation errors the last request's
                  prompt quoted (from the 2nd attempt on; else empty)
                - response_errors: Validation errors of the last response

        Example:
            >>> result = component.execute(data)
            >>> metadata = component.get_execution_metadata()
            >>> if metadata.requires_human_review:
            ...     print("Low confidence, review recommended")
        """
        return self._last_execution_metadata
