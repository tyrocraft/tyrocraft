"""Tests for PromptLoader class."""

import sys
import tempfile
from pathlib import Path

import pytest

# Import PromptLoader directly without importing agent_framework package
sys.path.insert(0, str(Path(__file__).parent.parent.parent))
from agent_framework.core import prompt_loader
PromptLoader = prompt_loader.PromptLoader


class TestPromptLoader:
    """Test suite for PromptLoader class."""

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

    def test_initialization(self, temp_prompt_dir):
        """Test PromptLoader initialization."""
        loader = PromptLoader(temp_prompt_dir)
        assert loader.prompt_directory == Path(temp_prompt_dir)
        assert isinstance(loader._prompt_cache, dict)
        assert len(loader._prompt_cache) == 0

    def test_initialization_creates_directory(self):
        """Test that PromptLoader creates directory if it doesn't exist."""
        with tempfile.TemporaryDirectory() as tmpdir:
            new_dir = Path(tmpdir) / "new_prompts"
            assert not new_dir.exists()

            loader = PromptLoader(str(new_dir))
            assert new_dir.exists()
            assert loader.prompt_directory == new_dir

    def test_load_prompt_markdown(self, temp_prompt_dir):
        """Test loading a markdown prompt."""
        loader = PromptLoader(temp_prompt_dir)
        content = loader.load_prompt("task_decomposer", "system")

        assert "task decomposition assistant" in content
        assert "Analyze tasks" in content

    def test_load_prompt_text(self, temp_prompt_dir):
        """Test loading a text prompt."""
        loader = PromptLoader(temp_prompt_dir)
        content = loader.load_prompt("task_decomposer", "user_template")

        assert "Task: {task_description}" in content
        assert "Context: {user_context:None provided}" in content

    def test_load_prompt_caching(self, temp_prompt_dir):
        """Test that prompts are cached."""
        loader = PromptLoader(temp_prompt_dir)

        # Load twice
        content1 = loader.load_prompt("task_decomposer", "system")
        content2 = loader.load_prompt("task_decomposer", "system")

        # Should return same content
        assert content1 == content2
        assert content1 is content2  # Same object from cache

        # Should be in cache
        cache_key = ("task_decomposer", "system")
        assert cache_key in loader._prompt_cache

    def test_load_prompt_not_found(self, temp_prompt_dir):
        """Test loading non-existent prompt."""
        loader = PromptLoader(temp_prompt_dir)

        with pytest.raises(FileNotFoundError) as exc_info:
            loader.load_prompt("nonexistent", "system")

        error_msg = str(exc_info.value)
        assert "Prompt file not found" in error_msg
        assert "nonexistent" in error_msg

    def test_load_prompt_type_not_found(self, temp_prompt_dir):
        """Test loading non-existent prompt type for existing component."""
        loader = PromptLoader(temp_prompt_dir)

        with pytest.raises(FileNotFoundError) as exc_info:
            loader.load_prompt("task_decomposer", "nonexistent_type")

        error_msg = str(exc_info.value)
        assert "Prompt file not found" in error_msg
        assert "nonexistent_type" in error_msg

    def test_render_prompt_simple(self):
        """Test rendering prompt with simple variables."""
        loader = PromptLoader()
        template = "Hello, {name}! Welcome to {place}."
        variables = {"name": "Alice", "place": "Wonderland"}

        result = loader.render_prompt(template, variables)

        assert result == "Hello, Alice! Welcome to Wonderland."

    def test_render_prompt_with_defaults(self):
        """Test rendering prompt with default values."""
        loader = PromptLoader()
        template = "Task: {task}\nContext: {context:No context provided}"
        variables = {"task": "Analyze data"}

        result = loader.render_prompt(template, variables)

        assert "Task: Analyze data" in result
        assert "Context: No context provided" in result

    def test_render_prompt_override_default(self):
        """Test that provided values override defaults."""
        loader = PromptLoader()
        template = "Context: {context:default value}"
        variables = {"context": "custom value"}

        result = loader.render_prompt(template, variables)

        assert result == "Context: custom value"

    def test_render_prompt_missing_required(self):
        """Test rendering with missing required variable."""
        loader = PromptLoader()
        template = "Hello, {name}!"
        variables = {}

        with pytest.raises(ValueError) as exc_info:
            loader.render_prompt(template, variables)

        error_msg = str(exc_info.value)
        assert "Missing required variable" in error_msg
        assert "name" in error_msg

    def test_render_prompt_preserves_formatting(self):
        """Test that rendering preserves whitespace and newlines."""
        loader = PromptLoader()
        template = """Task: {task}

Context:
  - {context}

Please analyze."""
        variables = {"task": "Test", "context": "Testing"}

        result = loader.render_prompt(template, variables)

        assert "\n\n" in result  # Preserves blank lines
        assert "  - Testing" in result  # Preserves indentation

    def test_render_prompt_with_special_characters(self):
        """Test rendering with special characters in values."""
        loader = PromptLoader()
        template = "Message: {msg}"
        variables = {"msg": "Hello {world}! This is $pecial."}

        result = loader.render_prompt(template, variables)

        assert result == "Message: Hello {world}! This is $pecial."

    def test_render_prompt_variable_with_colon_in_default(self):
        """Test variable with colon in the default value."""
        loader = PromptLoader()
        template = "URL: {url:http://example.com:8080}"
        variables = {}

        result = loader.render_prompt(template, variables)

        # Should use everything after first colon as default
        assert result == "URL: http://example.com:8080"

    def test_render_prompt_empty_template(self):
        """Test rendering empty template."""
        loader = PromptLoader()
        template = ""
        variables = {}

        result = loader.render_prompt(template, variables)

        assert result == ""

    def test_render_prompt_no_variables(self):
        """Test template without any variables."""
        loader = PromptLoader()
        template = "This is a static prompt with no variables."
        variables = {}

        result = loader.render_prompt(template, variables)

        assert result == template

    def test_render_prompt_nested_braces(self):
        """Test template with nested braces in values."""
        loader = PromptLoader()
        template = "Code: {code}"
        variables = {"code": "if (x > 0) { return true; }"}

        result = loader.render_prompt(template, variables)

        assert "if (x > 0) { return true; }" in result

    def test_render_prompt_multiple_variables(self):
        """Test rendering template with multiple variable substitutions."""
        loader = PromptLoader()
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

        result = loader.render_prompt(template, variables)

        assert "Component: task_decomposer" in result
        assert "Task: analyze" in result
        assert "Input: JSON" in result  # default
        assert "Output: JSON" in result  # default
        assert "Model: gpt-4" in result

    def test_get_available_prompts(self, temp_prompt_dir):
        """Test getting list of available prompts."""
        loader = PromptLoader(temp_prompt_dir)
        available = loader.get_available_prompts()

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
            loader = PromptLoader(tmpdir)
            available = loader.get_available_prompts()

            assert available == {}

    def test_get_available_prompts_nonexistent_dir(self):
        """Test get_available_prompts with non-existent directory."""
        with tempfile.TemporaryDirectory() as tmpdir:
            nonexistent = Path(tmpdir) / "does_not_exist"
            # Don't create it - PromptLoader will create it in __init__
            loader = PromptLoader(str(nonexistent))
            available = loader.get_available_prompts()

            # Directory exists but is empty
            assert available == {}

    def test_validate_prompt_library_success(self, temp_prompt_dir):
        """Test validating a valid prompt library."""
        loader = PromptLoader(temp_prompt_dir)

        # Exclude bad_encoding directory for this test
        (Path(temp_prompt_dir) / "bad_encoding").rename(
            Path(temp_prompt_dir).parent / "bad_encoding_moved"
        )

        is_valid, errors = loader.validate_prompt_library()

        assert is_valid is True
        assert errors == []

    def test_validate_prompt_library_bad_encoding(self, temp_prompt_dir):
        """Test validation catches non-UTF8 files."""
        loader = PromptLoader(temp_prompt_dir)

        is_valid, errors = loader.validate_prompt_library()

        # Should fail due to bad_encoding component
        assert is_valid is False
        assert len(errors) > 0
        assert any("UTF-8" in err or "bad_encoding" in err for err in errors)

    def test_validate_prompt_library_empty_component(self, temp_prompt_dir):
        """Test validation catches empty component directories."""
        loader = PromptLoader(temp_prompt_dir)

        # Create empty component directory
        empty_dir = Path(temp_prompt_dir) / "empty_component"
        empty_dir.mkdir()

        is_valid, errors = loader.validate_prompt_library()

        assert is_valid is False
        assert any("empty_component" in err and "no prompt files" in err for err in errors)

    def test_validate_prompt_library_no_components(self):
        """Test validation with directory containing no component directories."""
        with tempfile.TemporaryDirectory() as tmpdir:
            loader = PromptLoader(tmpdir)

            is_valid, errors = loader.validate_prompt_library()

            assert is_valid is False
            assert len(errors) > 0
            assert any("No component directories" in err for err in errors)

    def test_preload_prompts(self, temp_prompt_dir):
        """Test preloading multiple prompts."""
        loader = PromptLoader(temp_prompt_dir)

        # Initially cache is empty
        assert len(loader._prompt_cache) == 0

        # Preload multiple prompts
        loader.preload_prompts([
            ("task_decomposer", "system"),
            ("task_decomposer", "user_template"),
            ("task_clarifier", "system")
        ])

        # All prompts should now be in cache
        assert len(loader._prompt_cache) == 3
        assert ("task_decomposer", "system") in loader._prompt_cache
        assert ("task_decomposer", "user_template") in loader._prompt_cache
        assert ("task_clarifier", "system") in loader._prompt_cache

    def test_preload_prompts_nonexistent(self, temp_prompt_dir):
        """Test preloading raises error for non-existent prompts."""
        loader = PromptLoader(temp_prompt_dir)

        with pytest.raises(FileNotFoundError):
            loader.preload_prompts([
                ("task_decomposer", "system"),
                ("nonexistent", "system")  # This will fail
            ])

    def test_clear_cache(self, temp_prompt_dir):
        """Test clearing the prompt cache."""
        loader = PromptLoader(temp_prompt_dir)

        # Load a prompt
        loader.load_prompt("task_decomposer", "system")

        cache_key = ("task_decomposer", "system")
        assert cache_key in loader._prompt_cache

        # Clear cache
        loader.clear_cache()

        assert cache_key not in loader._prompt_cache
        assert len(loader._prompt_cache) == 0

    def test_clear_cache_and_reload(self, temp_prompt_dir):
        """Test that prompts can be reloaded after cache clear."""
        loader = PromptLoader(temp_prompt_dir)

        # Load a prompt
        content1 = loader.load_prompt("task_decomposer", "system")

        # Clear cache
        loader.clear_cache()

        # Reload the same prompt
        content2 = loader.load_prompt("task_decomposer", "system")

        # Content should be the same
        assert content1 == content2
        # But not the same object (reloaded from disk)
        assert content1 is not content2

    def test_thread_safety_cache(self, temp_prompt_dir):
        """Test that cache operations are thread-safe."""
        from concurrent.futures import ThreadPoolExecutor
        import threading

        loader = PromptLoader(temp_prompt_dir)

        def load_prompt_concurrent():
            return loader.load_prompt("task_decomposer", "system")

        # Load from multiple threads
        with ThreadPoolExecutor(max_workers=5) as executor:
            futures = [executor.submit(load_prompt_concurrent) for _ in range(10)]
            results = [f.result() for f in futures]

        # All results should be the same
        assert all(r == results[0] for r in results)
        # Cache should have exactly one entry
        assert len(loader._prompt_cache) == 1

    def test_load_prompt_default_parameter(self, temp_prompt_dir):
        """Test load_prompt with default prompt_type parameter."""
        loader = PromptLoader(temp_prompt_dir)

        # Should default to "system"
        content = loader.load_prompt("task_decomposer")

        assert "task decomposition assistant" in content

    def test_different_extensions_same_type(self, temp_prompt_dir):
        """Test that .md is preferred over .txt for same prompt type."""
        loader = PromptLoader(temp_prompt_dir)

        # Create a component with both .md and .txt for same type
        test_dir = Path(temp_prompt_dir) / "test_component"
        test_dir.mkdir()

        with open(test_dir / "prompt.md", "w") as f:
            f.write("This is markdown")

        with open(test_dir / "prompt.txt", "w") as f:
            f.write("This is text")

        # Should load .md first (it's checked first in the loop)
        content = loader.load_prompt("test_component", "prompt")
        assert content == "This is markdown"

    def test_integration_load_and_render(self, temp_prompt_dir):
        """Test integration of loading and rendering a template."""
        loader = PromptLoader(temp_prompt_dir)

        # Load template
        template = loader.load_prompt("task_decomposer", "user_template")

        # Render with variables
        rendered = loader.render_prompt(template, {
            "task_description": "Analyze Q4 sales data"
        })

        assert "Task: Analyze Q4 sales data" in rendered
        assert "Context: None provided" in rendered  # Default value used

    def test_multiple_loaders_independent_caches(self, temp_prompt_dir):
        """Test that multiple loader instances have independent caches."""
        loader1 = PromptLoader(temp_prompt_dir)
        loader2 = PromptLoader(temp_prompt_dir)

        # Load in first loader
        loader1.load_prompt("task_decomposer", "system")

        # Second loader cache should be empty
        assert len(loader1._prompt_cache) == 1
        assert len(loader2._prompt_cache) == 0

        # Load in second loader
        loader2.load_prompt("task_decomposer", "system")

        # Both should have their own cache entries
        assert len(loader1._prompt_cache) == 1
        assert len(loader2._prompt_cache) == 1


class TestDeprecatedFunctions:
    """Test backward-compatible deprecated functions."""

    @pytest.fixture
    def temp_prompt_dir(self):
        """Create a temporary directory with test prompts."""
        with tempfile.TemporaryDirectory() as tmpdir:
            prompt_dir = Path(tmpdir) / "prompts"
            prompt_dir.mkdir()

            decomposer_dir = prompt_dir / "task_decomposer"
            decomposer_dir.mkdir()

            with open(decomposer_dir / "system.md", "w") as f:
                f.write("System prompt")

            with open(decomposer_dir / "template.txt", "w") as f:
                f.write("Task: {task}")

            yield str(prompt_dir)

            # Reset global loader
            prompt_loader._GLOBAL_LOADER = None

    def test_set_and_get_prompt_directory(self, temp_prompt_dir):
        """Test deprecated set_prompt_directory and get_prompt_directory."""
        prompt_loader.set_prompt_directory(temp_prompt_dir)
        result = prompt_loader.get_prompt_directory()

        assert result == Path(temp_prompt_dir)

    def test_load_prompt_deprecated(self, temp_prompt_dir):
        """Test deprecated load_prompt function."""
        prompt_loader.set_prompt_directory(temp_prompt_dir)
        content = prompt_loader.load_prompt("task_decomposer", "system")

        assert "System prompt" in content

    def test_load_prompt_template_deprecated(self, temp_prompt_dir):
        """Test deprecated load_prompt_template function."""
        prompt_loader.set_prompt_directory(temp_prompt_dir)
        content = prompt_loader.load_prompt_template("task_decomposer", "template")

        assert "Task: {task}" in content

    def test_render_prompt_deprecated(self):
        """Test deprecated render_prompt function."""
        template = "Hello, {name}!"
        result = prompt_loader.render_prompt(template, {"name": "Alice"})

        assert result == "Hello, Alice!"

    def test_get_available_prompts_deprecated(self, temp_prompt_dir):
        """Test deprecated get_available_prompts function."""
        prompt_loader.set_prompt_directory(temp_prompt_dir)
        available = prompt_loader.get_available_prompts()

        assert "task_decomposer" in available

    def test_validate_prompt_library_deprecated(self, temp_prompt_dir):
        """Test deprecated validate_prompt_library function."""
        prompt_loader.set_prompt_directory(temp_prompt_dir)
        is_valid, errors = prompt_loader.validate_prompt_library()

        assert is_valid is True
        assert errors == []

    def test_clear_prompt_cache_deprecated(self, temp_prompt_dir):
        """Test deprecated clear_prompt_cache function."""
        prompt_loader.set_prompt_directory(temp_prompt_dir)

        # Load a prompt
        prompt_loader.load_prompt("task_decomposer", "system")

        # Clear cache
        prompt_loader.clear_prompt_cache()

        # Cache should be empty
        loader = prompt_loader._get_global_loader()
        assert len(loader._prompt_cache) == 0
