"""Tests for prompt_loader module."""

import tempfile
from pathlib import Path

import pytest

from agent_framework.core import prompt_loader


class TestPromptLoader:
    """Test suite for prompt loading functions."""

    @pytest.fixture
    def temp_prompt_dir(self):
        """Create a temporary directory with test prompts."""
        with tempfile.TemporaryDirectory() as tmpdir:
            prompt_dir = Path(tmpdir) / "prompts"
            prompt_dir.mkdir()

            # Create task_decomposer component
            decomposer_dir = prompt_dir / "task_decomposer"
            decomposer_dir.mkdir()

            system_prompt = """You are a task decomposition assistant.
Analyze tasks and break them down into subtasks."""
            with open(decomposer_dir / "system.md", "w") as f:
                f.write(system_prompt)

            user_template = """Task: {task_description}
Context: {user_context:None provided}
Please analyze this task."""
            with open(decomposer_dir / "user_template.txt", "w") as f:
                f.write(user_template)

            # Create task_clarifier component
            clarifier_dir = prompt_dir / "task_clarifier"
            clarifier_dir.mkdir()

            clarifier_system = "You are a task clarification assistant."
            with open(clarifier_dir / "system.md", "w") as f:
                f.write(clarifier_system)

            # Create a component with non-UTF8 file (for error testing)
            bad_dir = prompt_dir / "bad_encoding"
            bad_dir.mkdir()
            with open(bad_dir / "system.md", "wb") as f:
                f.write(b"\xff\xfe Invalid UTF-8")

            yield str(prompt_dir)

            # Clear cache after test
            prompt_loader.clear_prompt_cache()
            prompt_loader._PROMPT_DIRECTORY = None

    def test_set_and_get_prompt_directory(self, temp_prompt_dir):
        """Test setting and getting prompt directory."""
        prompt_loader.set_prompt_directory(temp_prompt_dir)
        result = prompt_loader.get_prompt_directory()

        assert result == Path(temp_prompt_dir)

    def test_load_prompt_markdown(self, temp_prompt_dir):
        """Test loading a markdown prompt."""
        prompt_loader.set_prompt_directory(temp_prompt_dir)
        content = prompt_loader.load_prompt("task_decomposer", "system")

        assert "task decomposition assistant" in content
        assert "Analyze tasks" in content

    def test_load_prompt_text(self, temp_prompt_dir):
        """Test loading a text prompt."""
        prompt_loader.set_prompt_directory(temp_prompt_dir)
        content = prompt_loader.load_prompt("task_decomposer", "user_template")

        assert "Task: {task_description}" in content
        assert "Context: {user_context:None provided}" in content

    def test_load_prompt_caching(self, temp_prompt_dir):
        """Test that prompts are cached."""
        prompt_loader.set_prompt_directory(temp_prompt_dir)

        # Load twice
        content1 = prompt_loader.load_prompt("task_decomposer", "system")
        content2 = prompt_loader.load_prompt("task_decomposer", "system")

        # Should return same content
        assert content1 == content2

        # Should be in cache
        cache_key = ("task_decomposer", "system")
        assert cache_key in prompt_loader._PROMPT_CACHE

    def test_load_prompt_not_found(self, temp_prompt_dir):
        """Test loading non-existent prompt."""
        prompt_loader.set_prompt_directory(temp_prompt_dir)

        with pytest.raises(FileNotFoundError) as exc_info:
            prompt_loader.load_prompt("nonexistent", "system")

        error_msg = str(exc_info.value)
        assert "Prompt file not found" in error_msg
        assert "nonexistent" in error_msg

    def test_load_prompt_template_alias(self, temp_prompt_dir):
        """Test load_prompt_template function."""
        prompt_loader.set_prompt_directory(temp_prompt_dir)

        # Should work the same as load_prompt
        content = prompt_loader.load_prompt_template("task_decomposer", "system")

        assert "task decomposition assistant" in content

    def test_render_prompt_simple(self):
        """Test rendering prompt with simple variables."""
        template = "Hello, {name}! Welcome to {place}."
        variables = {"name": "Alice", "place": "Wonderland"}

        result = prompt_loader.render_prompt(template, variables)

        assert result == "Hello, Alice! Welcome to Wonderland."

    def test_render_prompt_with_defaults(self):
        """Test rendering prompt with default values."""
        template = "Task: {task}\nContext: {context:No context provided}"
        variables = {"task": "Analyze data"}

        result = prompt_loader.render_prompt(template, variables)

        assert "Task: Analyze data" in result
        assert "Context: No context provided" in result

    def test_render_prompt_override_default(self):
        """Test that provided values override defaults."""
        template = "Context: {context:default value}"
        variables = {"context": "custom value"}

        result = prompt_loader.render_prompt(template, variables)

        assert result == "Context: custom value"

    def test_render_prompt_missing_required(self):
        """Test rendering with missing required variable."""
        template = "Hello, {name}!"
        variables = {}

        with pytest.raises(ValueError) as exc_info:
            prompt_loader.render_prompt(template, variables)

        error_msg = str(exc_info.value)
        assert "Missing required variable" in error_msg
        assert "name" in error_msg

    def test_render_prompt_preserves_formatting(self):
        """Test that rendering preserves whitespace and newlines."""
        template = """Task: {task}

Context:
  - {context}

Please analyze."""
        variables = {"task": "Test", "context": "Testing"}

        result = prompt_loader.render_prompt(template, variables)

        assert "\n\n" in result  # Preserves blank lines
        assert "  - Testing" in result  # Preserves indentation

    def test_get_available_prompts(self, temp_prompt_dir):
        """Test getting list of available prompts."""
        prompt_loader.set_prompt_directory(temp_prompt_dir)
        available = prompt_loader.get_available_prompts()

        assert isinstance(available, dict)
        assert "task_decomposer" in available
        assert "task_clarifier" in available

        # Check task_decomposer prompts
        decomposer_prompts = available["task_decomposer"]
        assert "system" in decomposer_prompts
        assert "user_template" in decomposer_prompts

        # Should be sorted
        assert decomposer_prompts == sorted(decomposer_prompts)

    def test_get_available_prompts_empty_dir(self):
        """Test get_available_prompts with empty directory."""
        with tempfile.TemporaryDirectory() as tmpdir:
            prompt_loader.set_prompt_directory(tmpdir)
            available = prompt_loader.get_available_prompts()

            assert available == {}

    def test_get_available_prompts_nonexistent_dir(self):
        """Test get_available_prompts with non-existent directory."""
        with tempfile.TemporaryDirectory() as tmpdir:
            nonexistent = Path(tmpdir) / "does_not_exist"
            prompt_loader.set_prompt_directory(str(nonexistent))
            available = prompt_loader.get_available_prompts()

            assert available == {}

    def test_validate_prompt_library_success(self, temp_prompt_dir):
        """Test validating a valid prompt library."""
        prompt_loader.set_prompt_directory(temp_prompt_dir)

        # Exclude bad_encoding directory for this test
        (Path(temp_prompt_dir) / "bad_encoding").rename(
            Path(temp_prompt_dir).parent / "bad_encoding_moved"
        )

        is_valid, errors = prompt_loader.validate_prompt_library()

        assert is_valid is True
        assert errors == []

    def test_validate_prompt_library_no_directory(self):
        """Test validation when directory doesn't exist."""
        with tempfile.TemporaryDirectory() as tmpdir:
            nonexistent = Path(tmpdir) / "does_not_exist"
            prompt_loader.set_prompt_directory(str(nonexistent))

            is_valid, errors = prompt_loader.validate_prompt_library()

            assert is_valid is False
            assert len(errors) > 0
            assert "does not exist" in errors[0]

    def test_validate_prompt_library_bad_encoding(self, temp_prompt_dir):
        """Test validation catches non-UTF8 files."""
        prompt_loader.set_prompt_directory(temp_prompt_dir)

        is_valid, errors = prompt_loader.validate_prompt_library()

        # Should fail due to bad_encoding component
        assert is_valid is False
        assert len(errors) > 0
        assert any("UTF-8" in err or "bad_encoding" in err for err in errors)

    def test_validate_prompt_library_empty_component(self, temp_prompt_dir):
        """Test validation catches empty component directories."""
        prompt_loader.set_prompt_directory(temp_prompt_dir)

        # Create empty component directory
        empty_dir = Path(temp_prompt_dir) / "empty_component"
        empty_dir.mkdir()

        is_valid, errors = prompt_loader.validate_prompt_library()

        assert is_valid is False
        assert any("empty_component" in err and "no prompt files" in err for err in errors)

    def test_clear_prompt_cache(self, temp_prompt_dir):
        """Test clearing the prompt cache."""
        prompt_loader.set_prompt_directory(temp_prompt_dir)

        # Load a prompt
        prompt_loader.load_prompt("task_decomposer", "system")

        cache_key = ("task_decomposer", "system")
        assert cache_key in prompt_loader._PROMPT_CACHE

        # Clear cache
        prompt_loader.clear_prompt_cache()

        assert cache_key not in prompt_loader._PROMPT_CACHE

    def test_multiple_variables_in_template(self):
        """Test rendering template with multiple variable substitutions."""
        template = """Component: {component}
Task: {task}
Input: {input_format:JSON}
Output: {output_format:JSON}
Model: {model}"""

        variables = {
            "component": "task_decomposer",
            "task": "analyze",
            "model": "gpt-4"
        }

        result = prompt_loader.render_prompt(template, variables)

        assert "Component: task_decomposer" in result
        assert "Task: analyze" in result
        assert "Input: JSON" in result  # default
        assert "Output: JSON" in result  # default
        assert "Model: gpt-4" in result

    def test_render_prompt_with_special_characters(self):
        """Test rendering with special characters in values."""
        template = "Message: {msg}"
        variables = {"msg": "Hello {world}! This is $pecial."}

        result = prompt_loader.render_prompt(template, variables)

        assert result == "Message: Hello {world}! This is $pecial."

    def test_default_prompt_directory(self):
        """Test that default directory is ./prompts."""
        # Reset global state
        prompt_loader._PROMPT_DIRECTORY = None

        directory = prompt_loader.get_prompt_directory()

        assert directory == Path("./prompts")


class TestPromptLoaderEdgeCases:
    """Test edge cases and unusual scenarios."""

    def test_variable_with_colon_in_default(self):
        """Test variable with colon in the default value."""
        template = "URL: {url:http://example.com:8080}"
        variables = {}

        result = prompt_loader.render_prompt(template, variables)

        # Should use everything after first colon as default
        assert result == "URL: http://example.com:8080"

    def test_empty_template(self):
        """Test rendering empty template."""
        template = ""
        variables = {}

        result = prompt_loader.render_prompt(template, variables)

        assert result == ""

    def test_template_with_no_variables(self):
        """Test template without any variables."""
        template = "This is a static prompt with no variables."
        variables = {}

        result = prompt_loader.render_prompt(template, variables)

        assert result == template

    def test_nested_braces_in_template(self):
        """Test template with nested braces."""
        template = "Code: {code}"
        variables = {"code": "if (x > 0) { return true; }"}

        result = prompt_loader.render_prompt(template, variables)

        assert "if (x > 0) { return true; }" in result
