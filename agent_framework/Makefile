# Agent Framework Makefile
# Build automation for workflow generation and testing

.PHONY: all build clean test test-unit test-integration validate help install lint

# Default target
all: build test

# Python executable
PYTHON := python3

# Directories
SCRIPTS_DIR := scripts
DIST_DIR := dist
TESTS_DIR := tests

#------------------------------------------------------------------------------
# Build Targets
#------------------------------------------------------------------------------

build: build-workflow-builder ## Build all distributable artifacts
	@echo "Build complete!"

build-workflow-builder: $(DIST_DIR)/workflow_builder.json ## Build workflow builder spec

$(DIST_DIR)/workflow_builder.json: templates/workflow_builder_template.json schemas/**/*.json prompts/**/*.md
	@echo "Building workflow_builder.json..."
	@mkdir -p $(DIST_DIR)
	$(PYTHON) $(SCRIPTS_DIR)/build_workflow_builder_spec.py \
		--template templates/workflow_builder_template.json \
		--output $(DIST_DIR)/workflow_builder.json \
		--validate \
		--verbose

build-dry-run: ## Show what would be built without writing files
	$(PYTHON) $(SCRIPTS_DIR)/build_workflow_builder_spec.py --dry-run --verbose

list-embeddable: ## List all files that can be embedded in workflows
	$(PYTHON) $(SCRIPTS_DIR)/build_workflow_builder_spec.py --list-files

#------------------------------------------------------------------------------
# Validation Targets
#------------------------------------------------------------------------------

validate: validate-schemas validate-workflows ## Run all validations

validate-schemas: ## Validate all JSON schemas
	@echo "Validating schemas..."
	@$(PYTHON) -c "from core import SchemaManager; sm = SchemaManager('./schemas'); \
		[sm.get_resolved_schema(s.stem) for s in __import__('pathlib').Path('./schemas').glob('*.json')]" && \
		echo "All schemas valid!" || echo "Schema validation failed!"

validate-workflows: $(DIST_DIR)/workflow_builder.json ## Validate built workflows
	@echo "Validating workflow_builder.json..."
	@$(PYTHON) -c "import json; \
		from core import UniversalWorkflowExecutor, SchemaManager; \
		wf = json.load(open('$(DIST_DIR)/workflow_builder.json')); \
		sm = SchemaManager('./schemas'); \
		class MockClient: \
			chat = type('chat', (), {'completions': type('completions', (), {'create': lambda **kw: None})()})(); \
		executor = UniversalWorkflowExecutor(MockClient(), sm); \
		valid, errors = executor.validate_workflow(wf); \
		print('Valid!' if valid else f'Errors: {errors}'); \
		exit(0 if valid else 1)"

#------------------------------------------------------------------------------
# Test Targets
#------------------------------------------------------------------------------

test: test-unit test-integration ## Run all tests

test-unit: ## Run unit tests
	@echo "Running unit tests..."
	$(PYTHON) -m pytest $(TESTS_DIR)/ -v --ignore=$(TESTS_DIR)/integration/ -x

test-integration: ## Run integration tests
	@echo "Running integration tests..."
	$(PYTHON) -m pytest $(TESTS_DIR)/integration/ -v -x

test-coverage: ## Run tests with coverage report
	@echo "Running tests with coverage..."
	$(PYTHON) -m pytest $(TESTS_DIR)/ -v --cov=core --cov=components --cov-report=html --cov-report=term

test-quick: ## Run quick smoke tests
	$(PYTHON) -m pytest $(TESTS_DIR)/ -v -x -q --ignore=$(TESTS_DIR)/integration/

#------------------------------------------------------------------------------
# Development Targets
#------------------------------------------------------------------------------

install: ## Install dependencies
	pip install -r requirements.txt

install-dev: install ## Install development dependencies
	pip install pytest pytest-cov mypy black flake8

lint: ## Run linters
	@echo "Running flake8..."
	flake8 core/ components/ scripts/ --max-line-length=100 --ignore=E501,W503
	@echo "Running mypy..."
	mypy core/ components/ --ignore-missing-imports || true

format: ## Format code with black
	black core/ components/ scripts/ tests/ --line-length=100

#------------------------------------------------------------------------------
# Cleanup Targets
#------------------------------------------------------------------------------

clean: ## Clean build artifacts
	@echo "Cleaning build artifacts..."
	rm -rf $(DIST_DIR)
	rm -rf __pycache__ **/__pycache__
	rm -rf .pytest_cache **/.pytest_cache
	rm -rf .mypy_cache **/.mypy_cache
	rm -rf htmlcov .coverage
	rm -rf *.egg-info

clean-all: clean ## Clean everything including caches
	find . -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
	find . -type f -name "*.pyc" -delete

#------------------------------------------------------------------------------
# Help
#------------------------------------------------------------------------------

help: ## Show this help message
	@echo "Agent Framework Build System"
	@echo ""
	@echo "Usage: make [target]"
	@echo ""
	@echo "Targets:"
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2}'
