"""Tests for BaseLLMComponent class."""

import json
import tempfile
from pathlib import Path
from typing import Any, Dict, Tuple
from unittest.mock import Mock, MagicMock

import pytest

from agent_framework.core import (
    BaseLLMComponent,
    SchemaManager,
    InputValidationError,
    OutputValidationError,
    LLMError
)


class MockLLMComponent(BaseLLMComponent):
    """Mock component for testing BaseLLMComponent."""

    def get_input_schema_name(self) -> str:
        return "mock_input"

    def get_output_schema_name(self) -> str:
        return "mock_output"

    def prepare_prompt(self, input_data: Dict[str, Any]) -> Tuple[str, str]:
        system = "You are a mock component."
        user = f"Process this: {input_data['message']}"
        return system, user


class TestBaseLLMComponent:
    """Test suite for BaseLLMComponent."""

    @pytest.fixture
    def schema_setup(self):
        """Create temporary schemas for testing."""
        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"
            schema_dir.mkdir()

            # Create input schema
            input_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["message"],
                "properties": {
                    "message": {"type": "string", "minLength": 1}
                }
            }
            with open(schema_dir / "mock_input.json", "w") as f:
                json.dump(input_schema, f)

            # Create output schema
            output_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["result", "confidence"],
                "properties": {
                    "result": {"type": "string"},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1}
                }
            }
            with open(schema_dir / "mock_output.json", "w") as f:
                json.dump(output_schema, f)

            schema_manager = SchemaManager(str(schema_dir))
            yield schema_manager

    @pytest.fixture
    def mock_llm_client(self):
        """Create a mock LLM client."""
        client = Mock()
        client.chat = Mock()
        client.chat.completions = Mock()
        return client

    def test_initialization(self, schema_setup, mock_llm_client):
        """Test component initialization."""
        component = MockLLMComponent(
            component_name="test_component",
            schema_manager=schema_setup,
            llm_client=mock_llm_client
        )

        assert component.component_name == "test_component"
        assert component.schema_manager == schema_setup
        assert component.llm_client == mock_llm_client
        assert component.max_retries == 3
        assert component._last_execution_metadata == {}

    def test_validate_input_valid(self, schema_setup, mock_llm_client):
        """Test input validation with valid data."""
        component = MockLLMComponent("test", schema_setup, mock_llm_client)
        data = {"message": "Hello, world!"}

        is_valid, errors = component.validate_input(data)

        assert is_valid is True
        assert errors == []

    def test_validate_input_invalid(self, schema_setup, mock_llm_client):
        """Test input validation with invalid data."""
        component = MockLLMComponent("test", schema_setup, mock_llm_client)
        data = {"wrong_field": "value"}

        is_valid, errors = component.validate_input(data)

        assert is_valid is False
        assert len(errors) > 0

    def test_validate_output_valid(self, schema_setup, mock_llm_client):
        """Test output validation with valid data."""
        component = MockLLMComponent("test", schema_setup, mock_llm_client)
        data = {"result": "success", "confidence": 0.95}

        is_valid, errors = component.validate_output(data)

        assert is_valid is True
        assert errors == []

    def test_validate_output_invalid(self, schema_setup, mock_llm_client):
        """Test output validation with invalid data."""
        component = MockLLMComponent("test", schema_setup, mock_llm_client)
        data = {"result": "success"}  # Missing confidence

        is_valid, errors = component.validate_output(data)

        assert is_valid is False
        assert len(errors) > 0

    def test_execute_success_first_attempt(self, schema_setup, mock_llm_client):
        """Test successful execution on first attempt."""
        # Setup mock response
        mock_response = Mock()
        mock_response.choices = [Mock()]
        mock_response.choices[0].message = Mock()
        mock_response.choices[0].message.content = json.dumps({
            "result": "processed",
            "confidence": 0.9
        })
        mock_response.usage = Mock()
        mock_response.usage.total_tokens = 100

        mock_llm_client.chat.completions.create = Mock(return_value=mock_response)

        component = MockLLMComponent("test", schema_setup, mock_llm_client)
        input_data = {"message": "test message"}

        result = component.execute(input_data)

        # Check result
        assert result["result"] == "processed"
        assert result["confidence"] == 0.9

        # Check metadata
        metadata = component.get_execution_metadata()
        assert metadata["attempts"] == 1
        assert metadata["confidence"] == 1.0
        assert metadata["input_valid"] is True
        assert metadata["output_valid"] is True
        assert metadata["requires_human_review"] is False
        assert metadata["total_tokens"] == 100

    def test_execute_input_validation_failure(self, schema_setup, mock_llm_client):
        """Test execution fails fast on invalid input."""
        component = MockLLMComponent("test", schema_setup, mock_llm_client)
        invalid_input = {}  # Missing required 'message'

        with pytest.raises(InputValidationError) as exc_info:
            component.execute(invalid_input)

        assert "message" in str(exc_info.value).lower()

        # LLM should not have been called
        mock_llm_client.chat.completions.create.assert_not_called()

    def test_execute_retry_on_validation_failure(self, schema_setup, mock_llm_client):
        """Test retry logic when output validation fails."""
        # First response: invalid (missing confidence)
        invalid_response = Mock()
        invalid_response.choices = [Mock()]
        invalid_response.choices[0].message = Mock()
        invalid_response.choices[0].message.content = json.dumps({
            "result": "processed"
        })
        invalid_response.usage = Mock()
        invalid_response.usage.total_tokens = 50

        # Second response: valid
        valid_response = Mock()
        valid_response.choices = [Mock()]
        valid_response.choices[0].message = Mock()
        valid_response.choices[0].message.content = json.dumps({
            "result": "processed",
            "confidence": 0.85
        })
        valid_response.usage = Mock()
        valid_response.usage.total_tokens = 60

        # Mock returns invalid first, then valid
        mock_llm_client.chat.completions.create = Mock(
            side_effect=[invalid_response, valid_response]
        )

        component = MockLLMComponent("test", schema_setup, mock_llm_client)
        input_data = {"message": "test"}

        result = component.execute(input_data)

        # Should succeed on second attempt
        assert result["confidence"] == 0.85

        # Check metadata
        metadata = component.get_execution_metadata()
        assert metadata["attempts"] == 2
        assert metadata["confidence"] == 0.8  # 1.0 - 0.2 for one retry
        assert metadata["output_valid"] is True
        assert metadata["total_tokens"] == 110  # 50 + 60

    def test_execute_max_retries_exhausted(self, schema_setup, mock_llm_client):
        """Test failure after exhausting max retries."""
        # Always return invalid response
        invalid_response = Mock()
        invalid_response.choices = [Mock()]
        invalid_response.choices[0].message = Mock()
        invalid_response.choices[0].message.content = json.dumps({
            "result": "processed"
            # Missing confidence
        })
        invalid_response.usage = Mock()
        invalid_response.usage.total_tokens = 50

        mock_llm_client.chat.completions.create = Mock(
            return_value=invalid_response
        )

        component = MockLLMComponent("test", schema_setup, mock_llm_client, max_retries=2)
        input_data = {"message": "test"}

        with pytest.raises(OutputValidationError) as exc_info:
            component.execute(input_data)

        error = exc_info.value
        assert error.attempts == 2
        assert len(error.all_errors) == 2

        # Should have tried max_retries times
        assert mock_llm_client.chat.completions.create.call_count == 2

    def test_execute_json_parsing_error(self, schema_setup, mock_llm_client):
        """Test handling of invalid JSON in LLM response."""
        # First response: invalid JSON
        invalid_json_response = Mock()
        invalid_json_response.choices = [Mock()]
        invalid_json_response.choices[0].message = Mock()
        invalid_json_response.choices[0].message.content = "Not valid JSON at all"
        invalid_json_response.usage = Mock()
        invalid_json_response.usage.total_tokens = 20

        # Second response: valid
        valid_response = Mock()
        valid_response.choices = [Mock()]
        valid_response.choices[0].message = Mock()
        valid_response.choices[0].message.content = json.dumps({
            "result": "success",
            "confidence": 0.9
        })
        valid_response.usage = Mock()
        valid_response.usage.total_tokens = 50

        mock_llm_client.chat.completions.create = Mock(
            side_effect=[invalid_json_response, valid_response]
        )

        component = MockLLMComponent("test", schema_setup, mock_llm_client)
        input_data = {"message": "test"}

        result = component.execute(input_data)

        # Should recover and succeed
        assert result["result"] == "success"

        metadata = component.get_execution_metadata()
        assert metadata["attempts"] == 2

    def test_execute_with_markdown_json(self, schema_setup, mock_llm_client):
        """Test parsing JSON from markdown code blocks."""
        # Response with markdown formatting
        md_response = Mock()
        md_response.choices = [Mock()]
        md_response.choices[0].message = Mock()
        md_response.choices[0].message.content = """```json
{
    "result": "success",
    "confidence": 0.95
}
```"""
        md_response.usage = Mock()
        md_response.usage.total_tokens = 50

        mock_llm_client.chat.completions.create = Mock(return_value=md_response)

        component = MockLLMComponent("test", schema_setup, mock_llm_client)
        input_data = {"message": "test"}

        result = component.execute(input_data)

        # Should successfully parse JSON from markdown
        assert result["result"] == "success"
        assert result["confidence"] == 0.95

    def test_get_execution_metadata(self, schema_setup, mock_llm_client):
        """Test execution metadata tracking."""
        valid_response = Mock()
        valid_response.choices = [Mock()]
        valid_response.choices[0].message = Mock()
        valid_response.choices[0].message.content = json.dumps({
            "result": "success",
            "confidence": 0.7
        })
        valid_response.usage = Mock()
        valid_response.usage.total_tokens = 100

        mock_llm_client.chat.completions.create = Mock(return_value=valid_response)

        component = MockLLMComponent("test", schema_setup, mock_llm_client)
        input_data = {"message": "test"}

        result = component.execute(input_data)
        metadata = component.get_execution_metadata()

        # Check all metadata fields
        assert metadata["component"] == "test"
        assert metadata["attempts"] == 1
        assert metadata["confidence"] == 1.0
        assert metadata["validation_errors"] == []
        assert metadata["input_valid"] is True
        assert metadata["output_valid"] is True
        assert metadata["requires_human_review"] is False
        assert metadata["total_tokens"] == 100
        assert metadata["execution_time_ms"] > 0

    def test_low_confidence_human_review_flag(self, schema_setup, mock_llm_client):
        """Test that low confidence triggers human review flag."""
        # Set up responses that require 2 retries (confidence = 0.6)
        responses = []

        # First attempt: invalid
        resp1 = Mock()
        resp1.choices = [Mock()]
        resp1.choices[0].message = Mock()
        resp1.choices[0].message.content = json.dumps({"result": "bad"})
        resp1.usage = Mock()
        resp1.usage.total_tokens = 50
        responses.append(resp1)

        # Second attempt: invalid
        resp2 = Mock()
        resp2.choices = [Mock()]
        resp2.choices[0].message = Mock()
        resp2.choices[0].message.content = json.dumps({"result": "bad2"})
        resp2.usage = Mock()
        resp2.usage.total_tokens = 50
        responses.append(resp2)

        # Third attempt: valid
        resp3 = Mock()
        resp3.choices = [Mock()]
        resp3.choices[0].message = Mock()
        resp3.choices[0].message.content = json.dumps({
            "result": "success",
            "confidence": 0.8
        })
        resp3.usage = Mock()
        resp3.usage.total_tokens = 50
        responses.append(resp3)

        mock_llm_client.chat.completions.create = Mock(side_effect=responses)

        component = MockLLMComponent("test", schema_setup, mock_llm_client)
        input_data = {"message": "test"}

        result = component.execute(input_data)
        metadata = component.get_execution_metadata()

        # After 3 attempts: confidence = 1.0 - 2*0.2 = 0.6 < 0.7
        assert metadata["attempts"] == 3
        assert metadata["confidence"] == 0.6
        assert metadata["requires_human_review"] is True

    def test_llm_error_handling(self, schema_setup, mock_llm_client):
        """Test handling of LLM communication errors."""
        # Make LLM client raise an exception
        mock_llm_client.chat.completions.create = Mock(
            side_effect=Exception("Connection error")
        )

        component = MockLLMComponent("test", schema_setup, mock_llm_client)
        input_data = {"message": "test"}

        with pytest.raises(LLMError) as exc_info:
            component.execute(input_data)

        assert "LLM call failed" in str(exc_info.value)
        assert "Connection error" in str(exc_info.value)

    def test_prepare_prompt_called(self, schema_setup, mock_llm_client):
        """Test that prepare_prompt is called with input data."""
        valid_response = Mock()
        valid_response.choices = [Mock()]
        valid_response.choices[0].message = Mock()
        valid_response.choices[0].message.content = json.dumps({
            "result": "success",
            "confidence": 0.9
        })
        valid_response.usage = Mock()
        valid_response.usage.total_tokens = 50

        mock_llm_client.chat.completions.create = Mock(return_value=valid_response)

        component = MockLLMComponent("test", schema_setup, mock_llm_client)
        input_data = {"message": "test message"}

        component.execute(input_data)

        # Check that LLM was called with prompts from prepare_prompt
        call_args = mock_llm_client.chat.completions.create.call_args
        messages = call_args.kwargs["messages"]

        assert len(messages) == 2
        assert messages[0]["role"] == "system"
        assert "mock component" in messages[0]["content"]
        assert messages[1]["role"] == "user"
        assert "test message" in messages[1]["content"]

    def test_correction_prompt_on_retry(self, schema_setup, mock_llm_client):
        """Test that correction prompt is used on retry."""
        # First response: invalid
        invalid_response = Mock()
        invalid_response.choices = [Mock()]
        invalid_response.choices[0].message = Mock()
        invalid_response.choices[0].message.content = json.dumps({"result": "bad"})
        invalid_response.usage = Mock()
        invalid_response.usage.total_tokens = 50

        # Second response: valid
        valid_response = Mock()
        valid_response.choices = [Mock()]
        valid_response.choices[0].message = Mock()
        valid_response.choices[0].message.content = json.dumps({
            "result": "fixed",
            "confidence": 0.9
        })
        valid_response.usage = Mock()
        valid_response.usage.total_tokens = 50

        mock_llm_client.chat.completions.create = Mock(
            side_effect=[invalid_response, valid_response]
        )

        component = MockLLMComponent("test", schema_setup, mock_llm_client)
        input_data = {"message": "test"}

        component.execute(input_data)

        # Second call should use correction prompt
        second_call = mock_llm_client.chat.completions.create.call_args_list[1]
        messages = second_call.kwargs["messages"]

        assert messages[0]["role"] == "system"
        assert "correction" in messages[0]["content"].lower()
        assert messages[1]["role"] == "user"
        assert "validation" in messages[1]["content"].lower() or "error" in messages[1]["content"].lower()


class TestCustomCorrectionMethods:
    """Test custom correction methods and Output-Transformer pattern."""

    @pytest.fixture
    def schema_setup(self):
        """Create temporary schemas for testing."""
        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"
            schema_dir.mkdir()

            # Create schemas
            input_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["message"],
                "properties": {"message": {"type": "string"}}
            }
            output_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["result", "confidence"],
                "properties": {
                    "result": {"type": "string"},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1}
                }
            }
            with open(schema_dir / "custom_input.json", "w") as f:
                json.dump(input_schema, f)
            with open(schema_dir / "custom_output.json", "w") as f:
                json.dump(output_schema, f)

            schema_manager = SchemaManager(str(schema_dir))
            yield schema_manager

    def test_custom_correction_system_prompt(self, schema_setup):
        """Test overriding get_correction_system_prompt."""
        class CustomCorrectionComponent(MockLLMComponent):
            def get_input_schema_name(self):
                return "custom_input"
            def get_output_schema_name(self):
                return "custom_output"
            def get_correction_system_prompt(self):
                return "Custom correction: Always add missing fields with defaults."

        mock_client = Mock()
        # First response: invalid (missing confidence)
        invalid_resp = Mock()
        invalid_resp.choices = [Mock()]
        invalid_resp.choices[0].message = Mock()
        invalid_resp.choices[0].message.content = json.dumps({"result": "test"})
        invalid_resp.usage = Mock()
        invalid_resp.usage.total_tokens = 50

        # Second response: valid
        valid_resp = Mock()
        valid_resp.choices = [Mock()]
        valid_resp.choices[0].message = Mock()
        valid_resp.choices[0].message.content = json.dumps({
            "result": "corrected",
            "confidence": 0.8
        })
        valid_resp.usage = Mock()
        valid_resp.usage.total_tokens = 50

        mock_client.chat.completions.create = Mock(
            side_effect=[invalid_resp, valid_resp]
        )

        component = CustomCorrectionComponent("test", schema_setup, mock_client)
        result = component.execute({"message": "test"})

        # Verify custom system prompt was used
        second_call = mock_client.chat.completions.create.call_args_list[1]
        messages = second_call.kwargs["messages"]
        assert "Custom correction" in messages[0]["content"]
        assert result["confidence"] == 0.8

    def test_apply_custom_correction(self, schema_setup):
        """Test apply_custom_correction hook."""
        class SmartCorrectionComponent(MockLLMComponent):
            def get_input_schema_name(self):
                return "custom_input"
            def get_output_schema_name(self):
                return "custom_output"
            def apply_custom_correction(self, invalid_output, errors, schema):
                # Add missing confidence field
                if any("confidence" in str(e) for e in errors):
                    try:
                        data = json.loads(invalid_output)
                        data["confidence"] = 0.5
                        return json.dumps(data)
                    except:
                        pass
                return None

        mock_client = Mock()
        # First response: invalid (missing confidence)
        invalid_resp = Mock()
        invalid_resp.choices = [Mock()]
        invalid_resp.choices[0].message = Mock()
        invalid_resp.choices[0].message.content = json.dumps({"result": "test"})
        invalid_resp.usage = Mock()
        invalid_resp.usage.total_tokens = 50

        mock_client.chat.completions.create = Mock(return_value=invalid_resp)

        component = SmartCorrectionComponent("test", schema_setup, mock_client)
        result = component.execute({"message": "test"})

        # Should succeed using custom correction without second LLM call
        assert result["result"] == "test"
        assert result["confidence"] == 0.5
        # Only one LLM call should have been made
        assert mock_client.chat.completions.create.call_count == 1

    def test_custom_correction_user_prompt(self, schema_setup):
        """Test overriding get_correction_user_prompt."""
        class PriorityCorrectionComponent(MockLLMComponent):
            def get_input_schema_name(self):
                return "custom_input"
            def get_output_schema_name(self):
                return "custom_output"
            def get_correction_user_prompt(self, invalid_output, errors, schema):
                base = super().get_correction_user_prompt(invalid_output, errors, schema)
                return f"PRIORITY: Fix required fields first!\n\n{base}"

        mock_client = Mock()
        # First response: invalid
        invalid_resp = Mock()
        invalid_resp.choices = [Mock()]
        invalid_resp.choices[0].message = Mock()
        invalid_resp.choices[0].message.content = json.dumps({"result": "test"})
        invalid_resp.usage = Mock()
        invalid_resp.usage.total_tokens = 50

        # Second response: valid
        valid_resp = Mock()
        valid_resp.choices = [Mock()]
        valid_resp.choices[0].message = Mock()
        valid_resp.choices[0].message.content = json.dumps({
            "result": "fixed",
            "confidence": 0.9
        })
        valid_resp.usage = Mock()
        valid_resp.usage.total_tokens = 50

        mock_client.chat.completions.create = Mock(
            side_effect=[invalid_resp, valid_resp]
        )

        component = PriorityCorrectionComponent("test", schema_setup, mock_client)
        result = component.execute({"message": "test"})

        # Verify custom user prompt was used
        second_call = mock_client.chat.completions.create.call_args_list[1]
        messages = second_call.kwargs["messages"]
        assert "PRIORITY: Fix required fields first!" in messages[1]["content"]


class TestHelperMethods:
    """Test helper methods for prompt preparation."""

    @pytest.fixture
    def component_setup(self):
        """Setup for helper method testing."""
        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"
            schema_dir.mkdir()
            prompts_dir = Path(tmpdir) / "prompts"
            prompts_dir.mkdir()
            comp_prompts = prompts_dir / "helper_test"
            comp_prompts.mkdir()

            # Create schemas
            for name in ["helper_input", "helper_output"]:
                schema = {
                    "$schema": "http://json-schema.org/draft-07/schema#",
                    "type": "object"
                }
                with open(schema_dir / f"{name}.json", "w") as f:
                    json.dump(schema, f)

            # Create system prompt
            with open(comp_prompts / "system.md", "w") as f:
                f.write("You are a helpful assistant.")

            schema_manager = SchemaManager(str(schema_dir))
            client = Mock()
            client.chat = Mock()
            client.chat.completions = Mock()
            yield schema_manager, client, str(prompts_dir)

    def test_format_validation_errors(self, component_setup):
        """Test _format_validation_errors helper."""
        schema_manager, client, prompts_dir = component_setup

        class HelperComponent(MockLLMComponent):
            def get_input_schema_name(self):
                return "helper_input"
            def get_output_schema_name(self):
                return "helper_output"

        component = HelperComponent("helper_test", schema_manager, client,
                                    prompt_directory=prompts_dir)

        errors = ["Missing field 'name'", "Invalid type for 'age'"]
        formatted = component._format_validation_errors(errors)

        assert "Missing field 'name'" in formatted
        assert "Invalid type for 'age'" in formatted
        assert formatted.startswith("  - ")

    def test_format_json_user_prompt(self, component_setup):
        """Test _format_json_user_prompt helper."""
        schema_manager, client, prompts_dir = component_setup

        class HelperComponent(MockLLMComponent):
            def get_input_schema_name(self):
                return "helper_input"
            def get_output_schema_name(self):
                return "helper_output"

        component = HelperComponent("helper_test", schema_manager, client,
                                    prompt_directory=prompts_dir)

        input_data = {"key": "value", "number": 42}

        # Test without instruction
        prompt = component._format_json_user_prompt(input_data)
        assert "```json" in prompt
        assert '"key": "value"' in prompt
        assert '"number": 42' in prompt

        # Test with instruction
        prompt_with_instr = component._format_json_user_prompt(
            input_data,
            instruction="Analyze this data:"
        )
        assert "Analyze this data:" in prompt_with_instr
        assert "```json" in prompt_with_instr

    def test_load_system_prompt(self, component_setup):
        """Test _load_system_prompt helper."""
        from agent_framework.core.prompt_loader import set_prompt_directory

        schema_manager, client, prompts_dir = component_setup
        set_prompt_directory(prompts_dir)

        class HelperComponent(MockLLMComponent):
            def get_input_schema_name(self):
                return "helper_input"
            def get_output_schema_name(self):
                return "helper_output"

        component = HelperComponent("helper_test", schema_manager, client,
                                    prompt_directory=prompts_dir)

        system_prompt = component._load_system_prompt()
        assert system_prompt == "You are a helpful assistant."

    def test_default_prepare_prompt(self, component_setup):
        """Test default prepare_prompt implementation."""
        from agent_framework.core.prompt_loader import set_prompt_directory

        schema_manager, client, prompts_dir = component_setup
        set_prompt_directory(prompts_dir)

        class MinimalComponent(BaseLLMComponent):
            def get_input_schema_name(self):
                return "helper_input"
            def get_output_schema_name(self):
                return "helper_output"
            # No prepare_prompt override - uses default

        component = MinimalComponent("helper_test", schema_manager, client,
                                     prompt_directory=prompts_dir)

        input_data = {"task": "test task"}
        system, user = component.prepare_prompt(input_data)

        # Should use default implementation
        assert system == "You are a helpful assistant."
        assert "```json" in user
        assert '"task": "test task"' in user


class TestBaseLLMComponentEdgeCases:
    """Test edge cases and unusual scenarios."""

    @pytest.fixture
    def simple_setup(self):
        """Minimal setup for edge case testing."""
        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"
            schema_dir.mkdir()

            # Minimal schemas
            for name in ["mock_input", "mock_output"]:
                schema = {
                    "$schema": "http://json-schema.org/draft-07/schema#",
                    "type": "object"
                }
                with open(schema_dir / f"{name}.json", "w") as f:
                    json.dump(schema, f)

            schema_manager = SchemaManager(str(schema_dir))
            client = Mock()
            client.chat = Mock()
            client.chat.completions = Mock()
            yield schema_manager, client

    def test_json_response_with_extra_text(self, simple_setup):
        """Test parsing JSON when response has extra text."""
        schema_manager, mock_client = simple_setup

        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message = Mock()
        response.choices[0].message.content = """Here is the result:
{
    "result": "success"
}
Hope this helps!"""
        response.usage = Mock()
        response.usage.total_tokens = 50

        mock_client.chat.completions.create = Mock(return_value=response)

        component = MockLLMComponent("test", schema_manager, mock_client)

        # Should extract JSON from text
        parsed = component._parse_llm_response(response.choices[0].message.content)
        assert parsed["result"] == "success"

    def test_metadata_copy_independence(self, simple_setup):
        """Test that metadata copy is independent."""
        schema_manager, mock_client = simple_setup

        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message = Mock()
        response.choices[0].message.content = "{}"
        response.usage = Mock()
        response.usage.total_tokens = 50

        mock_client.chat.completions.create = Mock(return_value=response)

        component = MockLLMComponent("test", schema_manager, mock_client)
        component.execute({"message": "test"})

        metadata1 = component.get_execution_metadata()
        metadata2 = component.get_execution_metadata()

        # Should be equal but not same object
        assert metadata1 == metadata2
        assert metadata1 is not metadata2


class TestBaseLLMComponentDirectUsage:
    """Test BaseLLMComponent can be used directly without subclassing."""

    @pytest.fixture
    def setup_direct_usage(self):
        """Setup for direct usage tests."""
        # Define schemas directly
        input_schema = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["message"],
            "properties": {
                "message": {"type": "string"}
            }
        }
        output_schema = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["result"],
            "properties": {
                "result": {"type": "string"}
            }
        }
        system_prompt = "You are a test assistant. Return JSON only."

        mock_client = Mock()
        client.chat = Mock()
        client.chat.completions = Mock()

        yield input_schema, output_schema, system_prompt, mock_client

    def test_direct_instantiation_with_schemas_and_prompt(self):
        """Test BaseLLMComponent can be instantiated directly with schemas and prompt."""
        input_schema = {
            "type": "object",
            "required": ["message"],
            "properties": {"message": {"type": "string"}}
        }
        output_schema = {
            "type": "object",
            "required": ["result"],
            "properties": {"result": {"type": "string"}}
        }
        system_prompt = "You are a test assistant."
        mock_client = Mock()

        # Should not raise since we provide schemas and prompt
        component = BaseLLMComponent(
            component_name="direct_test",
            llm_client=mock_client,
            input_schema=input_schema,
            output_schema=output_schema,
            system_prompt=system_prompt
        )

        # Check default schema names are generated
        assert component.get_input_schema_name() == "direct_test_input_schema"
        assert component.get_output_schema_name() == "direct_test_output_schema"

    def test_validation_requires_schemas(self):
        """Test that __init__ validates schema requirements."""
        mock_client = Mock()
        system_prompt = "Test prompt"

        # Should raise if neither schema_manager nor schemas provided
        with pytest.raises(ValueError) as exc_info:
            BaseLLMComponent(
                component_name="test",
                llm_client=mock_client,
                system_prompt=system_prompt
            )

        assert "schema_manager" in str(exc_info.value).lower()
        assert "input_schema" in str(exc_info.value).lower()

    def test_validation_requires_prompt(self):
        """Test that __init__ validates prompt requirements."""
        mock_client = Mock()
        input_schema = {"type": "object"}
        output_schema = {"type": "object"}

        # Should raise if neither prompt_directory nor system_prompt provided
        with pytest.raises(ValueError) as exc_info:
            BaseLLMComponent(
                component_name="test",
                llm_client=mock_client,
                input_schema=input_schema,
                output_schema=output_schema,
                prompt_directory=None
            )

        assert "prompt_directory" in str(exc_info.value).lower() or "system_prompt" in str(exc_info.value).lower()

    def test_validation_with_provided_schemas(self):
        """Test validation uses provided schemas instead of schema_manager."""
        input_schema = {
            "type": "object",
            "required": ["message"],
            "properties": {"message": {"type": "string"}}
        }
        output_schema = {
            "type": "object",
            "required": ["result"],
            "properties": {"result": {"type": "string"}}
        }
        mock_client = Mock()

        component = BaseLLMComponent(
            component_name="test",
            llm_client=mock_client,
            input_schema=input_schema,
            output_schema=output_schema,
            system_prompt="Test"
        )

        # Validate input
        is_valid, errors = component.validate_input({"message": "hello"})
        assert is_valid is True

        is_valid, errors = component.validate_input({"wrong": "field"})
        assert is_valid is False

        # Validate output
        is_valid, errors = component.validate_output({"result": "success"})
        assert is_valid is True

        is_valid, errors = component.validate_output({"wrong": "field"})
        assert is_valid is False

    def test_execution_with_direct_schemas_and_prompt(self):
        """Test full execution with directly provided schemas and prompt."""
        input_schema = {
            "type": "object",
            "required": ["message"],
            "properties": {"message": {"type": "string"}}
        }
        output_schema = {
            "type": "object",
            "required": ["result"],
            "properties": {"result": {"type": "string"}}
        }
        system_prompt = "You are a test assistant. Return JSON only."

        mock_client = Mock()
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message = Mock()
        response.choices[0].message.content = json.dumps({"result": "test output"})
        response.usage = Mock()
        response.usage.total_tokens = 50

        mock_client.chat.completions.create = Mock(return_value=response)

        component = BaseLLMComponent(
            component_name="test",
            llm_client=mock_client,
            input_schema=input_schema,
            output_schema=output_schema,
            system_prompt=system_prompt
        )

        result = component.execute({"message": "test input"})

        assert result["result"] == "test output"

        # Verify system prompt was used
        call_args = mock_client.chat.completions.create.call_args
        messages = call_args.kwargs["messages"]
        assert messages[0]["content"] == system_prompt

    def test_mixed_mode_with_schema_manager_and_prompt(self):
        """Test using schema_manager for schemas but providing prompt directly."""
        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"
            schema_dir.mkdir()

            # Create schemas
            input_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["message"],
                "properties": {"message": {"type": "string"}}
            }
            output_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "required": ["result"],
                "properties": {"result": {"type": "string"}}
            }

            with open(schema_dir / "test_input_schema.json", "w") as f:
                json.dump(input_schema, f)
            with open(schema_dir / "test_output_schema.json", "w") as f:
                json.dump(output_schema, f)

            schema_manager = SchemaManager(str(schema_dir))
            mock_client = Mock()
            system_prompt = "Custom system prompt"

            component = BaseLLMComponent(
                component_name="test",
                llm_client=mock_client,
                schema_manager=schema_manager,
                system_prompt=system_prompt
            )

            # Should use schema_manager for validation
            is_valid, _ = component.validate_input({"message": "test"})
            assert is_valid is True

            # Should use provided system_prompt
            assert component._load_system_prompt() == system_prompt


class TestDefaultSchemaNames:
    """Test auto-generated schema names from component_name."""

    def test_default_schema_name_generation(self):
        """Test that schema names are auto-generated from component_name."""
        input_schema = {"type": "object"}
        output_schema = {"type": "object"}
        mock_client = Mock()

        component = BaseLLMComponent(
            component_name="my_component",
            llm_client=mock_client,
            input_schema=input_schema,
            output_schema=output_schema,
            system_prompt="Test"
        )

        assert component.get_input_schema_name() == "my_component_input_schema"
        assert component.get_output_schema_name() == "my_component_output_schema"

    def test_schema_names_can_be_overridden(self):
        """Test that subclasses can still override schema name methods."""
        class CustomComponent(BaseLLMComponent):
            def get_input_schema_name(self):
                return "custom_input"

            def get_output_schema_name(self):
                return "custom_output"

        input_schema = {"type": "object"}
        output_schema = {"type": "object"}
        mock_client = Mock()

        component = CustomComponent(
            component_name="test",
            llm_client=mock_client,
            input_schema=input_schema,
            output_schema=output_schema,
            system_prompt="Test"
        )

        assert component.get_input_schema_name() == "custom_input"
        assert component.get_output_schema_name() == "custom_output"
