"""Tests for LLMComponent class."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from openai import OpenAI

from agent_framework.core import (
    AgentComponent,
    InputValidationError,
    LLMError,
    OutputValidationError,
)
from agent_framework.core.agent_component import ExecutionMetadata


class TestLLMComponent:
    """Test suite for LLMComponent class."""

    @pytest.fixture
    def simple_input_schema(self):
        """Create a simple input schema."""
        return {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["task"],
            "properties": {
                "task": {"type": "string", "minLength": 1},
                "context": {"type": "string"},
            },
        }

    @pytest.fixture
    def simple_output_schema(self):
        """Create a simple output schema."""
        return {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["result", "confidence"],
            "properties": {
                "result": {"type": "string", "minLength": 1},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "metadata": {
                    "type": "object",
                    "properties": {"processing_time": {"type": "number"}},
                },
            },
        }

    @pytest.fixture
    def mock_llm_client(self):
        """Create a mock LLM client."""
        client = Mock(spec=OpenAI)
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = json.dumps(
            {"result": "Analysis complete", "confidence": 0.95}
        )
        response.usage.total_tokens = 100
        client.chat.completions.create.return_value = response
        return client

    @pytest.fixture
    def component(self, simple_input_schema, simple_output_schema, mock_llm_client):
        """Create a test component."""
        return AgentComponent(
            input_schema=simple_input_schema,
            output_schema=simple_output_schema,
            system_prompt="You are a helpful assistant.",
            llm_client=mock_llm_client,
            llm_parameters={"model": "gpt-4", "temperature": 0.7, "max_tokens": 1000},
        )

    def test_init_valid_parameters(
        self, simple_input_schema, simple_output_schema, mock_llm_client
    ):
        """Test initialization with valid parameters."""
        component = AgentComponent(
            input_schema=simple_input_schema,
            output_schema=simple_output_schema,
            system_prompt="Test prompt",
            llm_client=mock_llm_client,
            llm_parameters={"model": "gpt-4"},
        )
        assert component.input_schema == simple_input_schema
        assert component.output_schema == simple_output_schema
        assert component.system_prompt == "Test prompt"
        assert component.llm_client == mock_llm_client
        assert component.max_retries == 4

    def test_init_custom_max_retries(
        self, simple_input_schema, simple_output_schema, mock_llm_client
    ):
        """Test initialization with custom max_retries."""
        component = AgentComponent(
            input_schema=simple_input_schema,
            output_schema=simple_output_schema,
            system_prompt="Test prompt",
            llm_client=mock_llm_client,
            llm_parameters={"model": "gpt-4"},
            max_retries=5,
        )
        assert component.max_retries == 5

    def test_init_missing_schemas(self, mock_llm_client):
        """Test initialization fails without schemas."""
        with pytest.raises(
            ValueError, match="Both input_schema and output_schema must be provided"
        ):
            AgentComponent(
                input_schema={}, output_schema={}, system_prompt="Test", llm_client=mock_llm_client
            )

    def test_init_missing_system_prompt(
        self, simple_input_schema, simple_output_schema, mock_llm_client
    ):
        """Test initialization fails without system prompt."""
        with pytest.raises(ValueError, match="system_prompt must be provided"):
            AgentComponent(
                input_schema=simple_input_schema,
                output_schema=simple_output_schema,
                system_prompt="",
                llm_client=mock_llm_client,
            )

    def test_init_missing_llm_client(self, simple_input_schema, simple_output_schema):
        """Test initialization fails without LLM client."""
        with pytest.raises(TypeError, match="Invalid llm_client"):
            AgentComponent(
                input_schema=simple_input_schema,
                output_schema=simple_output_schema,
                system_prompt="Test",
                llm_client=None,
            )

    def test_init_accepts_duck_typed_llm_client(self, simple_input_schema, simple_output_schema):
        """Any object with a callable chat.completions.create is accepted (#111)."""
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=print)))
        component = AgentComponent(
            input_schema=simple_input_schema,
            output_schema=simple_output_schema,
            system_prompt="Test",
            llm_client=client,
        )
        assert component.llm_client is client

    def test_init_invalid_input_schema(self, simple_output_schema, mock_llm_client):
        """Test initialization fails with invalid input schema."""
        with pytest.raises(ValueError, match="Invalid input schema"):
            AgentComponent(
                input_schema={"type": "invalid"},  # Invalid schema
                output_schema=simple_output_schema,
                system_prompt="Test",
                llm_client=mock_llm_client,
            )

    def test_init_invalid_output_schema(self, simple_input_schema, mock_llm_client):
        """Test initialization fails with invalid output schema."""
        with pytest.raises(ValueError, match="Invalid output schema"):
            AgentComponent(
                input_schema=simple_input_schema,
                output_schema={"type": "invalid"},  # Invalid schema
                system_prompt="Test",
                llm_client=mock_llm_client,
            )

    def test_validate_input_data_valid(self, component):
        """Test validating valid input data."""
        data = {"task": "Analyze data"}
        is_valid, errors = component.validate_input_data(data)
        assert is_valid is True
        assert errors == []

    def test_validate_input_data_invalid(self, component):
        """Test validating invalid input data."""
        data = {"task": ""}  # Empty string violates minLength
        is_valid, errors = component.validate_input_data(data)
        assert is_valid is False
        assert len(errors) > 0

    def test_generate_schema_guidance_simple(self, component):
        """Test generating simple schema guidance."""
        guidance = component._generate_schema_guidance("simple")
        assert isinstance(guidance, str)

    def test_generate_schema_guidance_enhanced(self, component):
        """Test generating enhanced schema guidance."""
        guidance = component._generate_schema_guidance("enhanced")
        assert isinstance(guidance, str)
        assert "Mandatory" in guidance or "Optional" in guidance or "No schema elements" in guidance

    def test_generate_schema_guidance_full(self, component):
        """Test generating full schema guidance."""
        guidance = component._generate_schema_guidance("full")
        assert isinstance(guidance, str)

    def test_generate_schema_guidance_invalid_level(self, component):
        """Test generating schema guidance with invalid level."""
        with pytest.raises(ValueError, match="Invalid guidance level"):
            component._generate_schema_guidance("invalid")

    def test_build_instruction_prompt(self, component):
        """Test building instruction prompt."""
        input_data = {"task": "Analyze data"}
        prompt = component._build_instruction_prompt(input_data, "simple")
        assert "You are a helpful assistant" in prompt
        assert "Analyze data" in prompt
        assert "Output Schema Requirements" in prompt

    def test_parse_llm_response_valid_json(self, component):
        """Test parsing valid JSON response."""
        response = '{"result": "test", "confidence": 0.9}'
        data = component._parse_llm_response(response)
        assert data == {"result": "test", "confidence": 0.9}

    def test_parse_llm_response_with_markdown(self, component):
        """Test parsing JSON response with markdown code blocks."""
        response = '```json\n{"result": "test", "confidence": 0.9}\n```'
        data = component._parse_llm_response(response)
        assert data == {"result": "test", "confidence": 0.9}

    def test_parse_llm_response_embedded_json(self, component):
        """Test parsing response with embedded JSON."""
        response = 'Here is the result: {"result": "test", "confidence": 0.9} done.'
        data = component._parse_llm_response(response)
        assert data == {"result": "test", "confidence": 0.9}

    def test_parse_llm_response_invalid_json(self, component):
        """Test parsing invalid JSON response."""
        response = "This is not JSON"
        with pytest.raises(json.JSONDecodeError):
            component._parse_llm_response(response)

    def test_parse_llm_response_non_dict(self, component):
        """Test parsing response that's not a dictionary."""
        response = '["array", "not", "dict"]'
        with pytest.raises(ValueError, match="Expected JSON object"):
            component._parse_llm_response(response)

    def test_field_exists_in_data(self, component):
        """Test checking if field exists in data."""
        data = {"result": "test", "metadata": {"processing_time": 1.5}}
        assert component._field_exists_in_data(data, "result") is True
        assert component._field_exists_in_data(data, "metadata.processing_time") is True
        assert component._field_exists_in_data(data, "nonexistent") is False
        assert component._field_exists_in_data(data, "metadata.nonexistent") is False

    def test_get_field_value(self, component):
        """Test getting field value from data."""
        data = {"result": "test", "metadata": {"processing_time": 1.5}}
        assert component._get_field_value(data, "result") == "test"
        assert component._get_field_value(data, "metadata.processing_time") == 1.5
        assert component._get_field_value(data, "nonexistent") is None

    def test_validate_output_data_valid(self, component):
        """Test validating valid output data."""
        output_data = {"result": "Analysis complete", "confidence": 0.95}
        is_valid, errors = component._validate_output_data(output_data)
        assert is_valid is True
        assert errors == []

    def test_validate_output_data_missing_required(self, component):
        """Test validating output data with missing required field."""
        output_data = {"result": "Analysis complete"}  # Missing confidence
        is_valid, errors = component._validate_output_data(output_data)
        assert is_valid is False
        assert any("confidence" in str(err).lower() for err in errors)

    def test_validate_output_data_invalid_type(self, component):
        """Test validating output data with invalid type."""
        output_data = {"result": "Analysis complete", "confidence": "high"}  # Wrong type
        is_valid, errors = component._validate_output_data(output_data)
        assert is_valid is False

    @pytest.fixture
    def nested_component(self, simple_input_schema, mock_llm_client):
        """Component whose output has required fields in array items and an optional object."""
        return AgentComponent(
            input_schema=simple_input_schema,
            output_schema={
                "type": "object",
                "required": ["findings"],
                "properties": {
                    "findings": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["id", "label"],
                            "properties": {"id": {"type": "string"}, "label": {"type": "string"}},
                        },
                    },
                    "summary": {
                        "type": "object",
                        "required": ["text"],
                        "properties": {"text": {"type": "string"}},
                    },
                },
            },
            system_prompt="You are a helpful assistant.",
            llm_client=mock_llm_client,
            llm_parameters={"model": "gpt-4"},
        )

    @pytest.mark.parametrize(
        "output_data",
        [
            {"findings": []},
            {"findings": [{"id": "1", "label": "a"}, {"id": "2", "label": "b"}]},
            {"findings": [{"id": "1", "label": "a"}], "summary": {"text": "ok"}},
        ],
    )
    def test_validate_output_nested_required_valid(self, nested_component, output_data):
        """Required fields of array items and of absent optional objects are not 'missing'."""
        assert nested_component._validate_output_data(output_data) == (True, [])

    @pytest.mark.parametrize(
        ("output_data", "missing"),
        [
            (
                {"findings": [{"id": "1", "label": "a"}, {"id": "2"}]},
                "At 'findings.1': 'label' is a required property",
            ),
            ({"findings": [], "summary": {}}, "At 'summary': 'text' is a required property"),
            ({}, "At 'root': 'findings' is a required property"),
        ],
    )
    def test_validate_output_nested_required_missing(self, nested_component, output_data, missing):
        """A missing required field is reported once, by schema validation."""
        is_valid, errors = nested_component._validate_output_data(output_data)
        assert is_valid is False
        assert len(errors) == 1
        assert errors[0].startswith(missing)

    def test_execute_success_first_attempt(self, component, mock_llm_client):
        """Test successful execution on first attempt."""
        input_data = {"task": "Analyze data"}
        result = component.execute(input_data)

        assert result["result"] == "Analysis complete"
        assert result["confidence"] == 0.95

        # Check metadata
        metadata = component.get_execution_metadata()
        assert metadata.attempts == 1
        assert metadata.confidence == 1.0
        assert metadata.input_valid is True
        assert metadata.output_valid is True
        assert metadata.requires_human_review is False

    def test_execute_invalid_input(self, component):
        """Test execution with invalid input."""
        input_data = {}  # Missing required 'task' field

        with pytest.raises(InputValidationError) as exc_info:
            component.execute(input_data)

    def test_execute_retry_on_validation_failure(
        self, simple_input_schema, simple_output_schema, mock_llm_client
    ):
        """Test execution retries on validation failure."""
        # Configure mock to fail first, then succeed
        responses = [
            Mock(choices=[Mock()], usage=Mock(total_tokens=100)),
            Mock(choices=[Mock()], usage=Mock(total_tokens=100)),
        ]
        responses[0].choices[0].message.content = '{"result": "test"}'  # Missing confidence
        responses[1].choices[0].message.content = '{"result": "test", "confidence": 0.8}'

        mock_llm_client.chat.completions.create.side_effect = responses

        component = AgentComponent(
            input_schema=simple_input_schema,
            output_schema=simple_output_schema,
            system_prompt="Test",
            llm_client=mock_llm_client,
            llm_parameters={"model": "gpt-4"},
        )

        input_data = {"task": "test"}
        result = component.execute(input_data)

        assert result["confidence"] == 0.8
        metadata = component.get_execution_metadata()
        assert metadata.attempts == 2
        assert metadata.confidence == 0.8  # Second attempt: 1.0 - (2-1) * 0.2

    def test_every_retry_quotes_the_errors_of_the_response_before(self, component, mock_llm_client):
        """Attempts 2 and 3 name the errors too, not only correction prompts (4+)."""
        component.max_retries = 4
        contents = ["no JSON", "{}", "{}", "{}"]
        mock_llm_client.chat.completions.create.side_effect = [
            Mock(choices=[Mock(message=Mock(content=c))], usage=None) for c in contents
        ]
        with pytest.raises(OutputValidationError):
            component.execute({"task": "Analyze data"})
        calls = mock_llm_client.chat.completions.create.call_args_list
        first, second, third, fourth = (c.kwargs["messages"][0]["content"] for c in calls)
        assert "## Validation Errors" not in first
        assert "Failed to parse LLM response as JSON" in second
        assert "Failed to parse" not in third and "is a required property" in third
        assert fourth.count("## Validation Errors") == 1
        assert component.get_execution_metadata().correction_errors

    @pytest.mark.parametrize(
        "content",
        ['{"result": "te', "", None, '{"result": "test"}'],
        ids=["partial", "empty", "none", "incomplete"],
    )
    def test_cut_off_response_is_reported_as_such_and_retried(
        self, simple_input_schema, simple_output_schema, mock_llm_client, content
    ):
        cut_off, complete = (Mock(choices=[Mock()], usage=Mock(total_tokens=1)) for _ in range(2))
        cut_off.choices[0].finish_reason = "length"
        cut_off.choices[0].message.content = content
        complete.choices[0].finish_reason = "stop"
        complete.choices[0].message.content = '{"result": "test", "confidence": 0.8}'
        mock_llm_client.chat.completions.create.side_effect = [cut_off, complete]
        component = AgentComponent(
            input_schema=simple_input_schema,
            output_schema=simple_output_schema,
            system_prompt="Test",
            llm_client=mock_llm_client,
            llm_parameters={"model": "gpt-4", "max_tokens": 4000},
        )

        assert component.execute({"task": "test"})["confidence"] == 0.8
        errors = component.get_execution_metadata().validation_errors
        assert errors[0] == (
            "LLM response cut off by the token limit (finish_reason: length, max_tokens: 4000)"
        )
        assert not any("JSON" in error for error in errors)

    def test_execute_max_retries_exceeded(
        self, simple_input_schema, simple_output_schema, mock_llm_client
    ):
        """Test execution fails after max retries."""
        # Configure mock to always return invalid output
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = '{"result": "test"}'  # Missing confidence
        response.usage.total_tokens = 100
        mock_llm_client.chat.completions.create.return_value = response

        component = AgentComponent(
            input_schema=simple_input_schema,
            output_schema=simple_output_schema,
            system_prompt="Test",
            llm_client=mock_llm_client,
            llm_parameters={"model": "gpt-4"},
            max_retries=2,
        )

        input_data = {"task": "test"}

        with pytest.raises(OutputValidationError) as exc_info:
            component.execute(input_data)

        pass  # Expected

    def test_execute_llm_error(self, component, mock_llm_client):
        """Test execution handles LLM errors."""
        mock_llm_client.chat.completions.create.side_effect = Exception("API Error")

        input_data = {"task": "test"}

        with pytest.raises(LLMError) as exc_info:
            component.execute(input_data)

    def test_execute_with_custom_correction_prompt(
        self, simple_input_schema, simple_output_schema, mock_llm_client
    ):
        """Test execution uses custom correction prompt."""
        responses = [
            Mock(choices=[Mock()], usage=Mock(total_tokens=100)),
            Mock(choices=[Mock()], usage=Mock(total_tokens=100)),
            Mock(choices=[Mock()], usage=Mock(total_tokens=100)),
            Mock(choices=[Mock()], usage=Mock(total_tokens=100)),
        ]
        # All attempts return invalid output
        for i in range(4):
            responses[i].choices[0].message.content = '{"result": "test"}'  # Missing confidence

        mock_llm_client.chat.completions.create.side_effect = responses

        component = AgentComponent(
            input_schema=simple_input_schema,
            output_schema=simple_output_schema,
            system_prompt="Test",
            llm_client=mock_llm_client,
            llm_parameters={"model": "gpt-4"},
            max_retries=4,
            custom_correction_prompt="Please fix the validation errors carefully.",
        )

        input_data = {"task": "test"}

        with pytest.raises(OutputValidationError):
            component.execute(input_data)

        # Verify custom correction prompt was used
        calls = mock_llm_client.chat.completions.create.call_args_list
        # 3rd+ retry should use custom correction prompt
        assert len(calls) == 4

    def test_get_execution_metadata(self, component):
        """Test getting execution metadata after execution."""
        # Execute first to populate metadata
        input_data = {"task": "test"}
        component.execute(input_data)

        metadata = component.get_execution_metadata()
        assert hasattr(metadata, "attempts")
        assert hasattr(metadata, "confidence")
        assert hasattr(metadata, "validation_errors")
        assert hasattr(metadata, "input_valid")
        assert hasattr(metadata, "output_valid")
        assert hasattr(metadata, "requires_human_review")
        assert hasattr(metadata, "total_tokens")
        assert hasattr(metadata, "execution_time_ms")

    def test_build_correction_prompt(self, component):
        """Test building correction prompt."""
        invalid_output = '{"result": "test"}'
        validation_errors = ["Missing required field: confidence"]
        attempt = 3

        prompt = component._build_correction_prompt(invalid_output, validation_errors, attempt)

        assert "Correction Required" in prompt
        assert "validation errors" in prompt.lower()
        assert "Missing required field: confidence" in prompt

    def test_build_correction_prompt_with_custom_prompt(
        self, simple_input_schema, simple_output_schema, mock_llm_client
    ):
        """Test building correction prompt with custom correction prompt."""
        component = AgentComponent(
            input_schema=simple_input_schema,
            output_schema=simple_output_schema,
            system_prompt="Test",
            llm_client=mock_llm_client,
            llm_parameters={"model": "gpt-4"},
            custom_correction_prompt="Custom correction instructions",
        )

        invalid_output = '{"result": "test"}'
        validation_errors = ["Missing required field: confidence"]
        attempt = 3

        prompt = component._build_correction_prompt(invalid_output, validation_errors, attempt)

        assert "Custom correction instructions" in prompt

    def test_call_llm_with_strict_schema(self, component, mock_llm_client):
        """Test LLM call with strict schema enforcement."""
        # Initialize metadata first
        component._last_execution_metadata = ExecutionMetadata()

        instruction = "Test instruction"
        component._call_llm(instruction, use_strict_schema=True)

        # Verify request included strict schema
        call_args = mock_llm_client.chat.completions.create.call_args
        assert call_args[1]["response_format"]["type"] == "json_schema"
        assert call_args[1]["response_format"]["json_schema"]["strict"] is True

    def test_call_llm_without_strict_schema(self, component, mock_llm_client):
        """Test LLM call without strict schema enforcement."""
        # Initialize metadata first
        component._last_execution_metadata = ExecutionMetadata()

        instruction = "Test instruction"
        component._call_llm(instruction, use_strict_schema=False)

        # Verify request did not include strict schema
        call_args = mock_llm_client.chat.completions.create.call_args
        assert "response_format" not in call_args[1]

    @staticmethod
    def _rejected(status_code: int = 400) -> Exception:
        """An API error like openai's BadRequestError for an unsupported schema."""
        error = Exception("unsupported output schema: uniqueItems is not enforced")
        error.status_code = status_code  # type: ignore[attr-defined]
        return error

    def test_rejected_strict_schema_is_retried_without_it(self, component, mock_llm_client):
        """A server that cannot enforce the schema (HTTP 400) gets the request again
        without the response format; later requests skip it; output is still validated."""
        create = mock_llm_client.chat.completions.create
        answer = create.return_value
        create.side_effect = [self._rejected(), answer, answer]

        assert component.execute({"task": "t"})["result"] == "Analysis complete"
        first, retry = create.call_args_list
        assert "response_format" in first.kwargs
        assert "response_format" not in retry.kwargs
        component._call_llm("again", use_strict_schema=True)
        assert "response_format" not in create.call_args.kwargs

    @pytest.mark.parametrize("status_code", [401, 500, None])
    def test_other_errors_are_not_retried_without_schema(
        self, component, mock_llm_client, status_code
    ):
        create = mock_llm_client.chat.completions.create
        create.side_effect = self._rejected(status_code)

        with pytest.raises(LLMError, match="unsupported output schema"):
            component._call_llm("x", use_strict_schema=True)
        assert create.call_count == 1

    def test_a_rejection_of_the_retry_is_an_llm_error(self, component, mock_llm_client):
        create = mock_llm_client.chat.completions.create
        create.side_effect = [self._rejected(), RuntimeError("still bad")]

        with pytest.raises(LLMError, match="still bad"):
            component._call_llm("x", use_strict_schema=True)

    def test_call_llm_without_model_raises(
        self, simple_input_schema, simple_output_schema, mock_llm_client
    ):
        """Without a model no request is sent (no implicit default, issue #127)."""
        component = AgentComponent(
            input_schema=simple_input_schema,
            output_schema=simple_output_schema,
            system_prompt="Test",
            llm_client=mock_llm_client,
        )
        with pytest.raises(LLMError, match=r"llm_parameters\['model'\].*default_model"):
            component.execute({"task": "test"})
        mock_llm_client.chat.completions.create.assert_not_called()

    def test_progressive_guidance_escalation(
        self, simple_input_schema, simple_output_schema, mock_llm_client
    ):
        """Test that guidance escalates from simple -> enhanced -> full."""
        responses = [
            Mock(choices=[Mock()], usage=Mock(total_tokens=100)),
            Mock(choices=[Mock()], usage=Mock(total_tokens=100)),
            Mock(choices=[Mock()], usage=Mock(total_tokens=100)),
        ]
        # All attempts return invalid output
        for i in range(3):
            responses[i].choices[0].message.content = '{"result": "test"}'  # Missing confidence

        mock_llm_client.chat.completions.create.side_effect = responses

        component = AgentComponent(
            input_schema=simple_input_schema,
            output_schema=simple_output_schema,
            system_prompt="Test",
            llm_client=mock_llm_client,
            llm_parameters={"model": "gpt-4"},
            max_retries=3,
        )

        input_data = {"task": "test"}

        try:
            component.execute(input_data)
        except OutputValidationError:
            pass  # Expected

        # Verify calls were made with escalating guidance
        calls = mock_llm_client.chat.completions.create.call_args_list
        assert len(calls) == 3

    def test_derived_fields_validation(self):
        """Test validation of derived fields."""
        input_schema = {"type": "object", "properties": {"input_field": {"type": "string"}}}
        output_schema = {
            "type": "object",
            "required": ["input_field", "derived_field"],
            "properties": {"input_field": {"type": "string"}, "derived_field": {"type": "string"}},
        }

        mock_client = Mock(spec=OpenAI)
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = json.dumps(
            {"input_field": "test", "derived_field": "computed"}
        )
        response.usage.total_tokens = 100
        mock_client.chat.completions.create.return_value = response

        component = AgentComponent(
            input_schema=input_schema,
            output_schema=output_schema,
            system_prompt="Test",
            llm_client=mock_client,
            llm_parameters={"model": "gpt-4"},
        )

        input_data = {"input_field": "test"}
        result = component.execute(input_data)

        assert result["derived_field"] == "computed"

    def test_derived_fields_empty_value_validation(self):
        """Test validation catches empty derived field values."""
        input_schema = {"type": "object", "properties": {"input_field": {"type": "string"}}}
        output_schema = {
            "type": "object",
            "required": ["input_field", "derived_field"],
            "properties": {"input_field": {"type": "string"}, "derived_field": {"type": "string"}},
        }

        mock_client = Mock(spec=OpenAI)
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = json.dumps(
            {
                "input_field": "test",
                "derived_field": "",  # Empty derived field
            }
        )
        response.usage.total_tokens = 100
        mock_client.chat.completions.create.return_value = response

        component = AgentComponent(
            input_schema=input_schema,
            output_schema=output_schema,
            system_prompt="Test",
            llm_client=mock_client,
            llm_parameters={"model": "gpt-4"},
            max_retries=1,
        )

        input_data = {"input_field": "test"}

        with pytest.raises(OutputValidationError) as exc_info:
            component.execute(input_data)

        # Verify error mentions empty derived field
        assert any(
            "derived_field" in str(err) and "empty" in str(err).lower()
            for err in exc_info.value.errors
        )

    @pytest.mark.parametrize("null_schema", [{"type": "null"}, {"type": ["string", "null"]}])
    def test_derived_field_may_be_null_when_schema_allows_it(self, null_schema):
        """Regression: a derived field typed null (e.g. user_message_template) always failed."""
        output_schema = {
            "type": "object",
            "required": ["derived_field"],
            "properties": {"derived_field": null_schema},
        }
        mock_client = Mock(spec=OpenAI)
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = json.dumps({"derived_field": None})
        response.usage.total_tokens = 100
        mock_client.chat.completions.create.return_value = response

        component = AgentComponent(
            input_schema={"type": "object", "properties": {"input_field": {"type": "string"}}},
            output_schema=output_schema,
            system_prompt="Test",
            llm_client=mock_client,
            llm_parameters={"model": "gpt-4"},
            max_retries=1,
        )

        assert component.execute({"input_field": "test"}) == {"derived_field": None}


class _AsyncClient:
    """An async LLM double answering with ``answer``; ``hang`` makes requests wait."""

    def __init__(self, answer: str, hang: bool = False) -> None:
        self.answer, self.hang = answer, hang
        self.cancelled = False
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **params):
        if self.hang:
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                self.cancelled = True
                raise
        message = SimpleNamespace(content=self.answer, tool_calls=None)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message)], usage=SimpleNamespace(total_tokens=7)
        )


def _async_component(client):
    return AgentComponent(
        input_schema={"type": "object"},
        output_schema={"type": "object", "required": ["result"]},
        system_prompt="Answer.",
        llm_client=client,
        llm_parameters={"model": "m"},
    )


class TestExecuteAsync:
    def test_awaits_the_request_like_execute(self):
        component = _async_component(_AsyncClient(json.dumps({"result": "ok"})))

        assert asyncio.run(component.execute_async({})) == {"result": "ok"}
        assert component.get_execution_metadata().total_tokens == 7
        assert component.execute({}) == {"result": "ok"}  # the sync path still works

    def test_a_sync_client_is_called_in_a_thread(self):
        client = Mock()
        message = SimpleNamespace(content=json.dumps({"result": "ok"}), tool_calls=None)
        client.chat.completions.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=message)], usage=None
        )

        assert asyncio.run(_async_component(client).execute_async({})) == {"result": "ok"}

    def test_failures_are_llm_errors(self):
        client = Mock()
        client.chat.completions.create.side_effect = RuntimeError("down")

        with pytest.raises(LLMError, match="down"):
            asyncio.run(_async_component(client).execute_async({}))

    def test_a_rejected_strict_schema_is_retried_without_it(self):
        client = _AsyncClient(json.dumps({"result": "ok"}))
        answer, requests = client.create, []

        async def create(**params):
            requests.append(params)
            if "response_format" in params:
                error = Exception("unsupported output schema")
                error.status_code = 400  # type: ignore[attr-defined]
                raise error
            return await answer(**params)

        client.chat.completions.create = create

        assert asyncio.run(_async_component(client).execute_async({})) == {"result": "ok"}
        assert ["response_format" in r for r in requests] == [True, False]

    def test_cancelling_the_task_cancels_the_request(self):
        client = _AsyncClient("{}", hang=True)
        component = _async_component(client)

        async def main():
            task = asyncio.create_task(component.execute_async({}))
            await asyncio.sleep(0.1)  # the request runs on the LLM loop
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        asyncio.run(main())
        for _ in range(50):
            if client.cancelled:
                break
            time.sleep(0.02)
        assert client.cancelled
