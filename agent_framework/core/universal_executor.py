"""Universal Workflow Executor for Agent Framework.

This module provides the core execution engine for running workflow definitions.
It supports:
- Sequential, parallel, and DAG-based execution modes
- Dynamic component instantiation from workflow specs
- JSONPath-based dependency resolution
- Recursive subtask execution
- Result aggregation and error handling
"""

import asyncio
import concurrent.futures
import copy
import json
import logging
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Type, Union

from jsonpath_ng import parse as jsonpath_parse
from jsonpath_ng.exceptions import JsonPathParserError

from .base_component import BaseLLMComponent, InputValidationError, OutputValidationError
from .execution_context import (
    DependencyGraph,
    ExecutionContext,
    ExecutionMode,
    ExecutionStatus,
    SubtaskResult,
    WorkflowResult,
)
from .logging_utils import (
    LogContext,
    StructuredLogger,
    create_execution_logger,
    timed_operation,
)
from .schema_manager import SchemaManager


class WorkflowExecutionError(Exception):
    """Base exception for workflow execution errors."""

    def __init__(self, message: str, subtask_id: Optional[str] = None, details: Optional[Dict] = None):
        super().__init__(message)
        self.subtask_id = subtask_id
        self.details = details or {}


class DependencyResolutionError(WorkflowExecutionError):
    """Error resolving dependencies between subtasks."""
    pass


class ComponentInstantiationError(WorkflowExecutionError):
    """Error creating component instance."""
    pass


class TokenBudgetExceededError(WorkflowExecutionError):
    """Token budget exceeded during execution."""
    pass


class TimeoutError(WorkflowExecutionError):
    """Workflow or subtask timeout."""
    pass


# Component type registry mapping
COMPONENT_REGISTRY: Dict[str, Type[BaseLLMComponent]] = {}


def register_component(component_type: str, component_class: Type[BaseLLMComponent]) -> None:
    """Register a component type for dynamic instantiation.

    Args:
        component_type: Type name as used in workflow definitions
        component_class: Component class to instantiate
    """
    COMPONENT_REGISTRY[component_type] = component_class


def _try_import_components() -> None:
    """Attempt to import and register standard components.

    This function silently fails if components cannot be imported,
    allowing the executor to work with inline component definitions only.
    """
    try:
        from agent_framework.components import (
            TaskDecomposer,
            DataContractDesigner,
            ModelMetadataCurator,
            ModelRecommender,
            MethodRecommender,
            RicePromptBuilder,
            CreatePromptBuilder,
            ChainOfThoughtPromptBuilder,
            FewShotPromptBuilder,
            RtfPromptBuilder,
            ZeroShotPromptBuilder,
            ReactPromptBuilder,
        )

        register_component("task_decomposer", TaskDecomposer)
        register_component("data_contract_designer", DataContractDesigner)
        register_component("model_metadata_curator", ModelMetadataCurator)
        register_component("model_recommender", ModelRecommender)
        register_component("method_recommender", MethodRecommender)
        register_component("rice_prompt_builder", RicePromptBuilder)
        register_component("create_prompt_builder", CreatePromptBuilder)
        register_component("chain_of_thought_prompt_builder", ChainOfThoughtPromptBuilder)
        register_component("few_shot_prompt_builder", FewShotPromptBuilder)
        register_component("rtf_prompt_builder", RtfPromptBuilder)
        register_component("zero_shot_prompt_builder", ZeroShotPromptBuilder)
        register_component("react_prompt_builder", ReactPromptBuilder)
    except Exception:
        # Components not available - will use inline definitions only
        # This can happen due to ImportError, or other errors in component initialization
        pass


class UniversalWorkflowExecutor:
    """Universal executor for workflow definitions.

    This class executes workflow definitions by:
    1. Validating the workflow against the schema
    2. Building a dependency graph from subtask definitions
    3. Executing subtasks in topological order
    4. Resolving data dependencies using JSONPath
    5. Aggregating results according to workflow configuration
    """

    def __init__(
        self,
        llm_client: Any,
        schema_manager: Optional[SchemaManager] = None,
        prompt_directory: Optional[str] = None,
        max_parallel_workers: int = 5,
        default_timeout_ms: int = 300000,
        logger: Optional[StructuredLogger] = None,
        json_logging: bool = False
    ):
        """Initialize the Universal Workflow Executor.

        Args:
            llm_client: LLM client for component execution (OpenAI-compatible)
            schema_manager: Schema manager for validation (created if None)
            prompt_directory: Directory for prompt templates
            max_parallel_workers: Maximum concurrent subtask executions
            default_timeout_ms: Default timeout for workflow execution
            logger: Structured logger instance
            json_logging: Whether to output JSON logs
        """
        self.llm_client = llm_client
        self.schema_manager = schema_manager or SchemaManager(
            str(Path(__file__).parent.parent / "schemas")
        )
        self.prompt_directory = prompt_directory or str(
            Path(__file__).parent.parent / "prompts"
        )
        self.max_parallel_workers = max_parallel_workers
        self.default_timeout_ms = default_timeout_ms
        self.json_logging = json_logging
        self._logger = logger
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=max_parallel_workers
        )

        # Try to register standard components
        _try_import_components()

    def _get_logger(self, execution_id: str, workflow_id: str) -> StructuredLogger:
        """Get or create logger for execution."""
        if self._logger:
            return self._logger
        return create_execution_logger(
            execution_id=execution_id,
            workflow_id=workflow_id,
            json_output=self.json_logging
        )

    def execute(
        self,
        workflow: Dict[str, Any],
        input_data: Dict[str, Any],
        execution_id: Optional[str] = None
    ) -> WorkflowResult:
        """Execute a workflow definition with provided input.

        Args:
            workflow: Workflow definition dictionary
            input_data: Input data matching workflow's input_schema
            execution_id: Optional execution ID (generated if None)

        Returns:
            WorkflowResult with execution status and outputs

        Raises:
            WorkflowExecutionError: If workflow execution fails
        """
        # Create execution context
        context = ExecutionContext(
            workflow_id=workflow.get("workflow_id", "unknown"),
            workflow_name=workflow.get("name", ""),
            workflow_input=input_data,
            started_at=datetime.now()
        )
        if execution_id:
            context.execution_id = execution_id

        # Set token budget from global config
        global_config = workflow.get("global_config", {})
        context.token_budget = global_config.get("token_budget", 20000)

        # Set timeout
        total_timeout_ms = global_config.get("total_timeout_ms", self.default_timeout_ms)
        context.timeout_at = context.started_at + timedelta(milliseconds=total_timeout_ms)

        # Get logger
        logger = self._get_logger(context.execution_id, context.workflow_id)
        logger.set_context(LogContext(
            execution_id=context.execution_id,
            workflow_id=context.workflow_id
        ))

        started_at = time.perf_counter()

        try:
            # Validate workflow
            self._validate_workflow(workflow, logger)

            # Validate input
            if "input_schema" in workflow:
                self._validate_input(workflow["input_schema"], input_data, logger)

            # Build dependency graph
            subtasks = workflow.get("subtasks", [])
            graph = self._build_dependency_graph(subtasks, logger)

            logger.workflow_started(
                workflow_id=context.workflow_id,
                execution_id=context.execution_id,
                subtask_count=len(subtasks)
            )

            # Execute based on mode
            execution_mode = workflow.get("execution_mode", "dag")
            if execution_mode == "sequential":
                self._execute_sequential(workflow, graph, context, logger)
            elif execution_mode == "parallel":
                self._execute_parallel(workflow, graph, context, logger)
            else:  # dag
                self._execute_dag(workflow, graph, context, logger)

            # Aggregate results
            output = self._aggregate_results(workflow, context, logger)

            # Build result
            execution_time_ms = int((time.perf_counter() - started_at) * 1000)
            result = WorkflowResult(
                execution_id=context.execution_id,
                workflow_id=context.workflow_id,
                status=ExecutionStatus.SUCCESS,
                output=output,
                subtask_results=context.subtask_results,
                total_tokens_used=context.total_tokens_used,
                execution_time_ms=execution_time_ms,
                started_at=context.started_at,
                completed_at=datetime.now()
            )

            logger.workflow_completed(
                workflow_id=context.workflow_id,
                execution_id=context.execution_id,
                status="success",
                execution_time_ms=execution_time_ms,
                tokens_used=context.total_tokens_used
            )

            return result

        except Exception as e:
            execution_time_ms = int((time.perf_counter() - started_at) * 1000)

            error_details = {
                "type": type(e).__name__,
                "message": str(e),
            }
            if isinstance(e, WorkflowExecutionError):
                error_details["subtask_id"] = e.subtask_id
                error_details["details"] = e.details

            logger.workflow_completed(
                workflow_id=context.workflow_id,
                execution_id=context.execution_id,
                status="failed",
                execution_time_ms=execution_time_ms,
                tokens_used=context.total_tokens_used
            )

            return WorkflowResult(
                execution_id=context.execution_id,
                workflow_id=context.workflow_id,
                status=ExecutionStatus.FAILED,
                output=None,
                subtask_results=context.subtask_results,
                total_tokens_used=context.total_tokens_used,
                execution_time_ms=execution_time_ms,
                started_at=context.started_at,
                completed_at=datetime.now(),
                error=error_details
            )

    def _validate_workflow(self, workflow: Dict[str, Any], logger: StructuredLogger) -> None:
        """Validate workflow against schema."""
        try:
            is_valid, errors = self.schema_manager.validate(
                workflow, "workflow_definition_schema"
            )
            if not is_valid:
                raise WorkflowExecutionError(
                    f"Invalid workflow definition: {'; '.join(errors)}"
                )
        except Exception as e:
            if not isinstance(e, WorkflowExecutionError):
                logger.warning(f"Schema validation skipped: {e}")

    def _validate_input(
        self,
        schema: Dict[str, Any],
        input_data: Dict[str, Any],
        logger: StructuredLogger
    ) -> None:
        """Validate workflow input against schema."""
        is_valid, errors = self.schema_manager.validate_with_schema(input_data, schema)
        if not is_valid:
            raise WorkflowExecutionError(
                f"Invalid workflow input: {'; '.join(errors)}"
            )

    def _build_dependency_graph(
        self,
        subtasks: List[Dict[str, Any]],
        logger: StructuredLogger
    ) -> DependencyGraph:
        """Build dependency graph from subtask definitions."""
        graph = DependencyGraph()

        for subtask in subtasks:
            subtask_id = subtask["subtask_id"]
            graph.add_node(subtask_id, subtask)

            # Add explicit dependencies
            for dep in subtask.get("depends_on", []):
                graph.add_edge(subtask_id, dep)

        # Validate no cycles
        try:
            graph.topological_sort()
        except ValueError as e:
            raise WorkflowExecutionError(f"Invalid workflow: {e}")

        return graph

    def _execute_sequential(
        self,
        workflow: Dict[str, Any],
        graph: DependencyGraph,
        context: ExecutionContext,
        logger: StructuredLogger
    ) -> None:
        """Execute subtasks in sequential order."""
        subtasks = workflow.get("subtasks", [])

        for subtask in subtasks:
            subtask_id = subtask["subtask_id"]

            # Check timeout
            if datetime.now() > context.timeout_at:
                raise TimeoutError(f"Workflow timeout exceeded", subtask_id=subtask_id)

            # Check condition
            if not self._check_condition(subtask, context, logger):
                context.mark_skipped(subtask_id, "Condition not met")
                continue

            # Execute subtask
            self._execute_subtask(subtask, workflow, context, logger)

    def _execute_parallel(
        self,
        workflow: Dict[str, Any],
        graph: DependencyGraph,
        context: ExecutionContext,
        logger: StructuredLogger
    ) -> None:
        """Execute all subtasks in parallel."""
        subtasks = workflow.get("subtasks", [])
        max_parallel = workflow.get("global_config", {}).get(
            "max_parallel_subtasks", self.max_parallel_workers
        )

        # Submit all subtasks
        futures = {}
        for subtask in subtasks:
            subtask_id = subtask["subtask_id"]

            if not self._check_condition(subtask, context, logger):
                context.mark_skipped(subtask_id, "Condition not met")
                continue

            future = self._executor.submit(
                self._execute_subtask, subtask, workflow, context, logger
            )
            futures[future] = subtask_id

        # Wait for completion
        for future in concurrent.futures.as_completed(futures):
            subtask_id = futures[future]
            try:
                future.result()
            except Exception as e:
                logger.error(f"Parallel subtask failed: {subtask_id}", error=str(e))

    def _execute_dag(
        self,
        workflow: Dict[str, Any],
        graph: DependencyGraph,
        context: ExecutionContext,
        logger: StructuredLogger
    ) -> None:
        """Execute subtasks in DAG order with parallel groups."""
        parallel_groups = graph.get_parallel_groups()
        max_parallel = workflow.get("global_config", {}).get(
            "max_parallel_subtasks", self.max_parallel_workers
        )

        for group_idx, group in enumerate(parallel_groups):
            # Check timeout
            if datetime.now() > context.timeout_at:
                raise TimeoutError("Workflow timeout exceeded")

            # Filter for subtasks that pass conditions
            executable = []
            for subtask_id in group:
                subtask = graph.nodes[subtask_id]
                if not self._check_condition(subtask, context, logger):
                    context.mark_skipped(subtask_id, "Condition not met")
                else:
                    executable.append(subtask)

            if not executable:
                continue

            if len(executable) == 1:
                # Single subtask - execute directly
                self._execute_subtask(executable[0], workflow, context, logger)
            else:
                # Multiple subtasks - execute in parallel
                logger.parallel_group_started(
                    group_id=f"group_{group_idx}",
                    subtask_ids=[s["subtask_id"] for s in executable]
                )

                futures = {}
                for subtask in executable[:max_parallel]:
                    future = self._executor.submit(
                        self._execute_subtask, subtask, workflow, context, logger
                    )
                    futures[future] = subtask["subtask_id"]

                remaining = executable[max_parallel:]

                while futures:
                    done, _ = concurrent.futures.wait(
                        futures.keys(),
                        return_when=concurrent.futures.FIRST_COMPLETED
                    )

                    for future in done:
                        subtask_id = futures.pop(future)
                        try:
                            future.result()
                        except Exception as e:
                            logger.error(f"Subtask failed: {subtask_id}", error=str(e))

                        # Submit next subtask if available
                        if remaining:
                            next_subtask = remaining.pop(0)
                            new_future = self._executor.submit(
                                self._execute_subtask, next_subtask, workflow, context, logger
                            )
                            futures[new_future] = next_subtask["subtask_id"]

    def _execute_subtask(
        self,
        subtask: Dict[str, Any],
        workflow: Dict[str, Any],
        context: ExecutionContext,
        logger: StructuredLogger
    ) -> None:
        """Execute a single subtask."""
        subtask_id = subtask["subtask_id"]
        component_def = subtask["component"]

        # Create log context for this subtask
        log_ctx = logger.get_context()
        if log_ctx:
            logger.set_context(log_ctx.with_subtask(subtask_id))

        started_at = datetime.now()
        start_time = time.perf_counter()

        try:
            # Check for recursive execution
            if subtask.get("recursive", {}).get("enabled", False):
                self._execute_recursive_subtask(subtask, workflow, context, logger)
                return

            # Resolve input mapping
            input_data = self._resolve_input_mapping(
                subtask.get("input_mapping", {}),
                context,
                logger
            )

            # Get retry config
            retry_config = subtask.get(
                "retry_config",
                workflow.get("global_config", {}).get("default_retry_config", {})
            )
            max_attempts = retry_config.get("max_attempts", 3)

            # Create component
            component = self._create_component(component_def, logger)

            # Execute with retries
            attempt = 0
            last_error = None

            while attempt < max_attempts:
                attempt += 1
                logger.subtask_started(
                    subtask_id=subtask_id,
                    component_name=component_def.get("component_name", component_def.get("component_type", "unknown")),
                    attempt=attempt
                )

                try:
                    # Check token budget
                    if not context.has_budget():
                        raise TokenBudgetExceededError(
                            f"Token budget exceeded: {context.total_tokens_used}/{context.token_budget}",
                            subtask_id=subtask_id
                        )

                    # Execute component
                    result = component.execute(input_data)
                    metadata = component.get_execution_metadata()

                    # Update context
                    tokens_used = metadata.get("total_tokens", 0)
                    context.add_tokens(tokens_used)
                    context.set_result(subtask_id, result)

                    # Record subtask result
                    execution_time_ms = int((time.perf_counter() - start_time) * 1000)
                    context.subtask_results[subtask_id] = SubtaskResult(
                        subtask_id=subtask_id,
                        status=ExecutionStatus.SUCCESS,
                        output=result,
                        attempts=attempt,
                        execution_time_ms=execution_time_ms,
                        tokens_used=tokens_used,
                        confidence=metadata.get("confidence", 1.0),
                        started_at=started_at,
                        completed_at=datetime.now()
                    )

                    logger.subtask_completed(
                        subtask_id=subtask_id,
                        status="success",
                        execution_time_ms=execution_time_ms,
                        tokens_used=tokens_used,
                        confidence=metadata.get("confidence", 1.0)
                    )

                    # Check token budget warning
                    budget_usage = context.total_tokens_used / context.token_budget
                    if budget_usage > 0.8:
                        logger.token_budget_warning(
                            used=context.total_tokens_used,
                            budget=context.token_budget,
                            percentage=budget_usage * 100
                        )

                    return

                except (InputValidationError, OutputValidationError) as e:
                    last_error = e
                    if attempt < max_attempts:
                        logger.subtask_retry(
                            subtask_id=subtask_id,
                            attempt=attempt,
                            max_attempts=max_attempts,
                            error=str(e)
                        )
                        # Apply backoff
                        backoff_ms = retry_config.get("initial_delay_ms", 1000)
                        backoff_mult = retry_config.get("backoff_multiplier", 2.0)
                        delay = backoff_ms * (backoff_mult ** (attempt - 1))
                        time.sleep(delay / 1000)

                except Exception as e:
                    last_error = e
                    break

            # All retries exhausted
            raise WorkflowExecutionError(
                f"Subtask failed after {attempt} attempts: {last_error}",
                subtask_id=subtask_id,
                details={"last_error": str(last_error)}
            )

        except Exception as e:
            execution_time_ms = int((time.perf_counter() - start_time) * 1000)

            # Handle error based on configuration
            error_handling = subtask.get(
                "error_handling",
                workflow.get("global_config", {}).get("default_error_handling", {})
            )

            error_info = {
                "type": type(e).__name__,
                "message": str(e)
            }

            context.subtask_results[subtask_id] = SubtaskResult(
                subtask_id=subtask_id,
                status=ExecutionStatus.FAILED,
                error=error_info,
                execution_time_ms=execution_time_ms,
                started_at=started_at,
                completed_at=datetime.now()
            )

            logger.subtask_completed(
                subtask_id=subtask_id,
                status="failed",
                execution_time_ms=execution_time_ms,
                tokens_used=0,
                confidence=0.0
            )

            if error_handling.get("continue_on_failure", False):
                # Use fallback value if provided
                fallback = error_handling.get("fallback_value")
                if fallback is not None:
                    context.set_result(subtask_id, fallback)
                else:
                    context.mark_failed(subtask_id, error_info)
            else:
                raise

        finally:
            # Restore original context
            if log_ctx:
                logger.set_context(log_ctx)

    def _execute_recursive_subtask(
        self,
        subtask: Dict[str, Any],
        workflow: Dict[str, Any],
        context: ExecutionContext,
        logger: StructuredLogger
    ) -> None:
        """Execute a subtask recursively over items."""
        subtask_id = subtask["subtask_id"]
        recursive_config = subtask["recursive"]

        # Get items to iterate over
        items_path = recursive_config.get("items_path", "")
        items = context.get_data_at_path(items_path)

        if not items or not isinstance(items, list):
            logger.warning(f"No items found at path: {items_path}")
            context.set_result(subtask_id, [])
            return

        # Check limits
        max_depth = recursive_config.get("max_depth", 5)
        max_iterations = recursive_config.get("max_iterations", 50)

        if context.recursion_depth >= max_depth:
            raise WorkflowExecutionError(
                f"Maximum recursion depth ({max_depth}) exceeded",
                subtask_id=subtask_id
            )

        if context.iteration_count + len(items) > max_iterations:
            items = items[:max_iterations - context.iteration_count]
            logger.warning(
                f"Limiting items to {len(items)} due to max_iterations ({max_iterations})"
            )

        logger.recursion_started(
            subtask_id=subtask_id,
            item_count=len(items),
            depth=context.recursion_depth + 1
        )

        # Execute for each item
        results = []
        item_var = recursive_config.get("item_variable", "item")

        for idx, item in enumerate(items):
            # Check termination condition
            term_condition = recursive_config.get("termination_condition")
            if term_condition and self._evaluate_condition(term_condition, context, logger):
                logger.info(f"Termination condition met at iteration {idx}")
                break

            # Create child context
            child_context = context.create_child_context(item, idx)
            child_context.iteration_count = context.iteration_count + idx + 1

            # Create modified subtask without recursive flag
            item_subtask = copy.deepcopy(subtask)
            del item_subtask["recursive"]

            # Add item to input mapping
            if "input_mapping" not in item_subtask:
                item_subtask["input_mapping"] = {}
            item_subtask["input_mapping"][item_var] = f"$.current.item"

            # Execute for this item
            self._execute_subtask(item_subtask, workflow, child_context, logger)

            # Collect result
            item_result = child_context.results.get(subtask_id)
            if item_result:
                results.append(item_result)

            # Merge token usage back
            context.merge_child_results(child_context)

        # Aggregate results
        aggregation = recursive_config.get("result_aggregation", {"strategy": "concat"})
        aggregated = self._aggregate_recursive_results(results, aggregation)

        context.set_result(subtask_id, aggregated)

    def _create_component(
        self,
        component_def: Dict[str, Any],
        logger: StructuredLogger
    ) -> BaseLLMComponent:
        """Create component instance from definition."""
        component_type = component_def.get("component_type", "custom")
        config = component_def.get("config", {})

        if component_type != "custom":
            # Use registered component
            if component_type not in COMPONENT_REGISTRY:
                raise ComponentInstantiationError(
                    f"Unknown component type: {component_type}"
                )

            component_class = COMPONENT_REGISTRY[component_type]
            return component_class(
                schema_manager=self.schema_manager,
                llm_client=self.llm_client,
                max_retries=config.get("max_retries", 3)
            )

        # Create inline component
        component_name = component_def.get("component_name", "inline_component")

        # Resolve schemas
        input_schema = self._resolve_schema_definition(component_def.get("input_schema", {}))
        output_schema = self._resolve_schema_definition(component_def.get("output_schema", {}))

        # Resolve prompt
        system_prompt = self._resolve_prompt_definition(component_def.get("system_prompt", ""))

        # Create component instance
        return BaseLLMComponent(
            component_name=component_name,
            llm_client=self.llm_client,
            max_retries=config.get("max_retries", 3),
            llm_temperature=config.get("temperature", 0.7),
            llm_max_tokens=config.get("max_tokens", 4096),
            input_schema=input_schema,
            output_schema=output_schema,
            system_prompt=system_prompt
        )

    def _resolve_schema_definition(self, schema_def: Union[str, Dict]) -> Dict[str, Any]:
        """Resolve schema from file reference or inline definition."""
        if isinstance(schema_def, dict):
            # Check for file reference
            if "path" in schema_def and "$schema" not in schema_def:
                # Load from file
                schema_name = schema_def["path"].replace(".json", "")
                return self.schema_manager.get_resolved_schema(schema_name)
            return schema_def
        return {"type": "object"}

    def _resolve_prompt_definition(self, prompt_def: Union[str, Dict]) -> str:
        """Resolve prompt from file reference or inline string."""
        if isinstance(prompt_def, dict):
            if "path" in prompt_def:
                # Load from file
                path = Path(self.prompt_directory) / prompt_def["path"]
                if path.exists():
                    return path.read_text()
            return ""
        return prompt_def

    def _resolve_input_mapping(
        self,
        mapping: Dict[str, str],
        context: ExecutionContext,
        logger: StructuredLogger
    ) -> Dict[str, Any]:
        """Resolve input mapping using JSONPath expressions."""
        result = {}

        for key, path in mapping.items():
            try:
                value = context.get_data_at_path(path)
                if value is not None:
                    result[key] = value
                    logger.dependency_resolved(
                        subtask_id=context.current_subtask_id or "unknown",
                        dependency_id=path,
                        data_size=len(str(value)) if value else 0
                    )
            except Exception as e:
                logger.warning(f"Failed to resolve path {path}: {e}")

        return result

    def _check_condition(
        self,
        subtask: Dict[str, Any],
        context: ExecutionContext,
        logger: StructuredLogger
    ) -> bool:
        """Check if subtask's execution condition is met."""
        condition = subtask.get("condition")
        if not condition:
            return True

        if "all" in condition:
            return all(
                self._evaluate_condition(c, context, logger)
                for c in condition["all"]
            )

        if "any" in condition:
            return any(
                self._evaluate_condition(c, context, logger)
                for c in condition["any"]
            )

        return True

    def _evaluate_condition(
        self,
        condition: Dict[str, Any],
        context: ExecutionContext,
        logger: StructuredLogger
    ) -> bool:
        """Evaluate a single condition expression."""
        field_path = condition.get("field", "")
        operator = condition.get("operator", "eq")
        expected = condition.get("value")

        actual = context.get_data_at_path(field_path)

        if operator == "eq":
            return actual == expected
        elif operator == "ne":
            return actual != expected
        elif operator == "gt":
            return actual is not None and actual > expected
        elif operator == "gte":
            return actual is not None and actual >= expected
        elif operator == "lt":
            return actual is not None and actual < expected
        elif operator == "lte":
            return actual is not None and actual <= expected
        elif operator == "in":
            return actual in expected if expected else False
        elif operator == "not_in":
            return actual not in expected if expected else True
        elif operator == "exists":
            return actual is not None
        elif operator == "not_exists":
            return actual is None
        elif operator == "contains":
            return expected in actual if actual else False

        return True

    def _aggregate_results(
        self,
        workflow: Dict[str, Any],
        context: ExecutionContext,
        logger: StructuredLogger
    ) -> Dict[str, Any]:
        """Aggregate results from all subtasks."""
        aggregation = workflow.get("result_aggregation", {"strategy": "merge"})
        strategy = aggregation.get("strategy", "merge")

        # Find final subtask output
        subtasks = workflow.get("subtasks", [])
        final_subtasks = [s for s in subtasks if s.get("is_final", False)]

        if final_subtasks:
            # Use final subtask output(s)
            if len(final_subtasks) == 1:
                final_id = final_subtasks[0]["subtask_id"]
                return context.results.get(final_id, {})
            else:
                # Multiple final subtasks - aggregate
                final_results = [
                    context.results.get(s["subtask_id"], {})
                    for s in final_subtasks
                ]
                return self._aggregate_recursive_results(final_results, aggregation)

        # No final subtask marked - use all results
        if strategy == "merge":
            merged = {}
            for subtask_id, result in context.results.items():
                if isinstance(result, dict) and not result.get("_error") and not result.get("_skipped"):
                    merged[subtask_id] = result
            return merged

        elif strategy == "last":
            # Return last successful result
            for subtask in reversed(subtasks):
                result = context.results.get(subtask["subtask_id"])
                if result and not result.get("_error") and not result.get("_skipped"):
                    return result
            return {}

        return context.results

    def _aggregate_recursive_results(
        self,
        results: List[Any],
        aggregation: Dict[str, Any]
    ) -> Any:
        """Aggregate results from recursive execution."""
        strategy = aggregation.get("strategy", "concat")

        if strategy == "concat":
            # Concatenate arrays or lists of results
            if all(isinstance(r, list) for r in results):
                combined = []
                for r in results:
                    combined.extend(r)
                return combined
            return results

        elif strategy == "merge":
            # Deep merge dictionaries
            merged = {}
            for result in results:
                if isinstance(result, dict):
                    merged = self._deep_merge(merged, result)
            return merged

        elif strategy == "first":
            return results[0] if results else None

        elif strategy == "last":
            return results[-1] if results else None

        return results

    def _deep_merge(self, base: Dict, overlay: Dict) -> Dict:
        """Deep merge two dictionaries."""
        result = base.copy()
        for key, value in overlay.items():
            if key in result and isinstance(result[key], dict) and isinstance(value, dict):
                result[key] = self._deep_merge(result[key], value)
            else:
                result[key] = value
        return result

    def validate_workflow(self, workflow: Dict[str, Any]) -> tuple[bool, List[str]]:
        """Validate a workflow definition without executing it.

        Args:
            workflow: Workflow definition to validate

        Returns:
            Tuple of (is_valid, list of error messages)
        """
        errors = []

        # Schema validation
        try:
            is_valid, schema_errors = self.schema_manager.validate(
                workflow, "workflow_definition_schema"
            )
            if not is_valid:
                errors.extend(schema_errors)
        except Exception as e:
            errors.append(f"Schema validation error: {e}")

        # Dependency validation
        try:
            subtasks = workflow.get("subtasks", [])
            graph = self._build_dependency_graph(subtasks, StructuredLogger())
            graph.topological_sort()
        except ValueError as e:
            errors.append(str(e))
        except Exception as e:
            errors.append(f"Dependency validation error: {e}")

        # Component validation
        for subtask in workflow.get("subtasks", []):
            component = subtask.get("component", {})
            comp_type = component.get("component_type", "custom")

            if comp_type != "custom" and comp_type not in COMPONENT_REGISTRY:
                errors.append(
                    f"Unknown component type '{comp_type}' in subtask '{subtask.get('subtask_id')}'"
                )

            if comp_type == "custom":
                if not component.get("input_schema"):
                    errors.append(
                        f"Missing input_schema for custom component in subtask '{subtask.get('subtask_id')}'"
                    )
                if not component.get("output_schema"):
                    errors.append(
                        f"Missing output_schema for custom component in subtask '{subtask.get('subtask_id')}'"
                    )
                if not component.get("system_prompt"):
                    errors.append(
                        f"Missing system_prompt for custom component in subtask '{subtask.get('subtask_id')}'"
                    )

        return len(errors) == 0, errors

    def close(self) -> None:
        """Clean up executor resources."""
        self._executor.shutdown(wait=True)
