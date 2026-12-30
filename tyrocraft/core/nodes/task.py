"""Task nodes: one LLM call, with the choice of its model, its prompt and its memory."""

import asyncio
import copy
import inspect
import json
from contextvars import ContextVar
from typing import Any, Dict, List, Optional, Tuple, cast
from urllib.parse import urlsplit

from jsonschema import Draft7Validator
from openai import OpenAI

from ..agent_component import AgentComponent, ChatCompletionsClient, instruction_prompt
from ..agent_memory import (
    CONTROL_GROUP,
    DEFAULT_CONTROL_SHARE,
    DEFAULT_MAX_INJECTED,
    DEFAULT_RETIRE_AFTER,
    LESSONS_GROUP,
    extract_lessons,
    fingerprint,
    format_prompt,
    in_control_group,
    lesson_for_upstream,
)
from ..assets import content_hash
from ..data_router import DataRouter
from ..effects import in_thread
from ..lessons_effect import TRIAL_SHARE
from ..llm_client import SyncLLMClient
from ..mcp_tools import NodeToolbox
from ..model_discovery import client_endpoint, reported_max_tokens
from ..model_registry import ModelRegistry
from ..schema_resolver import SchemaResolver
from ..status_logger import current_node_run_id, report_status
from ..workflow_exceptions import DataRoutingError, NodeExecutionError
from .base import NodeBase, NodeExecutionResult, logger

# A note from the person who asked for a retry, added to the retried task's prompt
_reviewer_note: ContextVar[Optional[str]] = ContextVar("reviewer_note", default=None)

# inherited_constraints fields added to each task node's system prompt
PROMPT_CONSTRAINTS = ("domain", "tone", "audience")

#: Stands for a task node's input (after input_mapping) in task_prompt_template
INPUT_PLACEHOLDER = "<the node's input after input_mapping>"


def constraints_prompt(inherited_constraints: Optional[Dict[str, Any]]) -> str:
    """A "Constraints" section with the inherited domain, tone and audience that are set."""
    constraints = inherited_constraints or {}
    lines = [
        f"- {name.capitalize()}: {constraints[name]}"
        for name in PROMPT_CONSTRAINTS
        if constraints.get(name)
    ]
    return "\n\n## Constraints\n" + "\n".join(lines) if lines else ""


def task_prompt_template(
    node: Dict[str, Any], workflow_definition: Dict[str, Any], schema_resolver: SchemaResolver
) -> str:
    """The prompt a task node's first attempt sends, with a placeholder for its input.

    Built as a run builds it: the resolved system prompt, the workflow's
    inherited constraints and the output schema guidance (``simple`` level)
    around ``INPUT_PLACEHOLDER``. At run time memory may add "Lessons from
    previous runs" to the system prompt, and retries escalate the guidance.

    Raises:
        WorkflowSchemaResolutionError: If the prompt or a schema can't be resolved
    """
    node_id = node.get("node_id")
    resolved = schema_resolver.resolve_agent_component_config(node["agent_component"], node_id)
    system_prompt = resolved["system_prompt"] + constraints_prompt(
        workflow_definition.get("inherited_constraints")
    )
    return instruction_prompt(system_prompt, resolved["output_schema"], INPUT_PLACEHOLDER)


def endpoint_host(client: Any) -> Optional[str]:
    """The ``host[:port]`` of a client's ``base_url`` (no credentials or path), if it has one."""
    base_url = getattr(client, "base_url", None)
    if base_url is None:
        return None
    try:
        parts = urlsplit(str(base_url))
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if not host:
        return None
    return f"{host}:{port}" if port else host


async def _execute_component(component: AgentComponent, input_data: Dict[str, Any]) -> Any:
    """Await the component's ``execute_async``; one without it executes in a thread."""
    if inspect.iscoroutinefunction(getattr(component, "execute_async", None)):
        return await component.execute_async(input_data)
    return await in_thread(component.execute, input_data)


def _reviewer_note_prompt() -> str:
    """The note of a person who asked to retry the node, for its system prompt."""
    note = _reviewer_note.get()
    return f"\n\n## Reviewer Note\n\n{note}" if note else ""


class TaskNodes(NodeBase):
    """Runs task nodes."""

    def _constraints_prompt(self) -> str:
        """A "Constraints" section with the inherited domain, tone and audience that are set."""
        return constraints_prompt(self._inherited_constraints)

    def _memory_settings(self, agent_config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """The global_config.memory settings if this task node uses memory, else None."""
        if self._memory is None or not agent_config.get("memory", True):
            return None
        settings: Dict[str, Any] = self._global_config.get("memory") or {}
        return settings if settings.get("enabled", True) else None

    def _recall(
        self, node_id: str, settings: Optional[Dict[str, Any]], node_fingerprint: str
    ) -> List[Dict[str, Any]]:
        """The lessons for the node's prompt (none without memory)."""
        if self._memory is None or settings is None:
            return []
        try:
            lessons = self._memory.recall(
                self._workflow_id or "unknown",
                node_id,
                node_fingerprint,
                limit=settings.get("max_injected", DEFAULT_MAX_INJECTED),
                workflow_scope=settings.get("workflow_scope", False),
                retire_after=settings.get("retire_after", DEFAULT_RETIRE_AFTER),
            )
        except Exception:
            logger.warning(f"Node {node_id}: recalling agent memory failed", exc_info=True)
            return []
        group = None
        node_run_id = current_node_run_id.get()
        if self._status_logger is not None and node_run_id:  # else nobody could compare
            share = self._control_share(node_id, settings, node_fingerprint, node_run_id)
            if any(not m["pinned"] for m in lessons):
                group = CONTROL_GROUP if in_control_group(node_run_id, share) else LESSONS_GROUP
            if group == CONTROL_GROUP:
                lessons = [m for m in lessons if m["pinned"]]
            # Exactly what the prompt gets
            self._log_memory(
                node_id, used=lessons, group=group, share=share, fingerprint=node_fingerprint
            )
        self._data_router.recalled[node_id] = (node_fingerprint, lessons)
        return lessons

    def _control_share(
        self, node_id: str, settings: Dict[str, Any], node_fingerprint: str, node_run_id: str
    ) -> float:
        """The share of the control group: the workflow's, or that of the node's trial. A retry
        keeps that of the first attempt, as another one could move it to the other group."""
        if "control_share" in settings:
            return float(settings["control_share"])
        assert self._memory is not None and self._status_logger is not None
        first = report_status(self._status_logger.get_node_memory, self._run_id, node_run_id)
        if first is not None and first.attempts:
            # An earlier version, which always took the default, didn't record it
            return DEFAULT_CONTROL_SHARE if first.share is None else float(first.share)
        try:
            return self._memory.control_share(
                self._workflow_id or "unknown", node_id, node_fingerprint
            )
        except Exception:
            logger.warning(f"Node {node_id}: reading agent memory failed", exc_info=True)
            return DEFAULT_CONTROL_SHARE

    def _count_trial(self, node_id: str, node_fingerprint: str, first_pass: bool) -> None:
        """Count the execution for the node's trial, by its first attempt."""
        node_run_id = current_node_run_id.get()
        if self._memory is None or self._status_logger is None or not node_run_id:
            return
        drawn = report_status(self._status_logger.get_node_memory, self._run_id, node_run_id)
        if drawn is None or not drawn.group or drawn.attempts != 1 or drawn.share != TRIAL_SHARE:
            return
        self._memory.count_trial(
            self._workflow_id or "unknown", node_id, node_fingerprint, drawn.group, first_pass
        )

    def _log_memory(self, node_id: str, **memory: Any) -> None:
        """Record on the node execution the lessons it used or learned (with a status logger)."""
        node_run_id = current_node_run_id.get()
        if self._status_logger is not None and node_run_id:
            report_status(
                self._status_logger.node_memory, self._run_id, node_run_id, node_id, **memory
            )

    def _log_request(
        self,
        component: AgentComponent,
        llm_parameters: Dict[str, Any],
        max_tokens_configured: Optional[int],
        system_prompt: str,
        toolbox: Optional[NodeToolbox],
    ) -> None:
        """Record on the node execution what its last LLM request was built from.

        With the asset snapshots, the lessons used and the reviewer note, this
        rebuilds the last request but for the data (input, earlier response):
        ``llm_parameters`` as sent, ``max_tokens_configured`` when the token
        budget capped them, ``llm_attempts`` (the prompt's guidance level),
        the errors a retry's prompt quoted and those of the last response,
        and hashes of the node's resolved system prompt and of each tool
        definition. The prompt's content is kept with ``capture_payloads``
        only (it can hold upstream data), tool definitions with ``record_assets``.
        """
        node_run_id = current_node_run_id.get()
        status = self._status_logger
        if status is None or not node_run_id:
            return
        metadata = component.get_execution_metadata()
        prompt_hash = content_hash(system_prompt)
        snapshots: List[Tuple[str, str, str]] = []
        if status.capture_payloads:
            snapshots.append((prompt_hash, "system_prompt", system_prompt))
        tools = []
        for spec in toolbox.specs if toolbox is not None else []:
            definition = json.dumps(spec.openai_tool(), sort_keys=True, ensure_ascii=False)
            tools.append(
                {"server": spec.server, "tool": spec.name, "hash": content_hash(definition)}
            )
            if status.record_assets:
                snapshots.append((tools[-1]["hash"], "tool", definition))
        request: Dict[str, Any] = {
            "llm_parameters": dict(llm_parameters),
            "llm_attempts": metadata.attempts,
            "correction_errors": metadata.correction_errors,
            "validation_errors": metadata.response_errors,
            "system_prompt_hash": prompt_hash,
            "tools": tools,
        }
        if llm_parameters.get("max_tokens") != max_tokens_configured:
            request["max_tokens_configured"] = max_tokens_configured
        report_status(status.node_request, node_run_id, request, snapshots)

    def _remember(
        self,
        node_id: str,
        component: AgentComponent,
        node_fingerprint: str,
        used: List[Dict[str, Any]],
        input_mapping: Dict[str, Any],
    ) -> None:
        """Record what the node's run taught; a memory failure never fails the node."""
        metadata = component.get_execution_metadata()
        if self._memory is None:
            return
        if not metadata.input_valid:
            self._teach_upstream(node_id, component, input_mapping)
            return
        if not metadata.output_valid and not metadata.validation_errors:
            return  # no answer (the request failed): neither a mistake nor a clean run
        lessons = extract_lessons(metadata, component.output_schema)
        try:
            self._memory.record(
                self._workflow_id or "unknown",
                node_id,
                node_fingerprint,
                lessons,
                run_id=self._run_id,
                node_run_id=current_node_run_id.get(),
                used=used,
            )
            first_pass = metadata.output_valid and metadata.attempts == 1
            self._count_trial(node_id, node_fingerprint, first_pass)
        except Exception:
            logger.warning(f"Node {node_id}: recording agent memory failed", exc_info=True)
            return
        if lessons:
            self._log_memory(node_id, learned=lessons)

    def _propose(self, node: Dict[str, Any], lesson: str, responder: Optional[str]) -> None:
        """Propose what a person told or gave a failed task node as a lesson, if the
        workflow learns from people."""
        settings = self._memory_settings(node.get("agent_component") or {})
        if self._memory is None or not (settings or {}).get("learn_from_people"):
            return
        node_id = node.get("node_id", "unknown")
        if node.get("node_type", "task") != "task":
            return
        try:
            self._memory.propose(
                self._workflow_id or "unknown",
                node_id,
                lesson,
                run_id=self._run_id,
                node_run_id=current_node_run_id.get(),
                proposed_by=responder,
            )
        except Exception:
            logger.warning(f"Node {node_id}: recording agent memory failed", exc_info=True)

    def _teach_upstream(
        self, node_id: str, component: AgentComponent, input_mapping: Dict[str, Any]
    ) -> None:
        """Record why the node's input was invalid for the nodes whose output it is."""
        taught = []
        for error in component.get_execution_metadata().validation_errors:
            found = lesson_for_upstream(error, component.input_schema, input_mapping, node_id)
            if self._memory is None or found is None or found in taught:
                continue
            source, lesson = found
            # Unknown in a resumed run that reuses the node's output: its latest run counts
            source_fingerprint, used = self._data_router.recalled.get(source, (None, []))
            try:
                stored = self._memory.teach(
                    self._workflow_id or "unknown",
                    source,
                    lesson,
                    run_id=self._run_id,
                    node_run_id=current_node_run_id.get(),
                    fingerprint=source_fingerprint,
                    used=any(m["lesson"] == lesson for m in used),
                )
            except Exception:
                logger.warning(f"Node {node_id}: recording agent memory failed", exc_info=True)
                return
            if stored:
                taught.append(found)
        if taught:
            self._log_memory(node_id, learned=[f"[{source}] {lesson}" for source, lesson in taught])

    def _validate_model_requirements(self, model_id: str, requirements: Dict[str, Any]) -> bool:
        """Validate if a model meets the specified requirements.

        Args:
            model_id: The model identifier to validate
            requirements: Model requirements dictionary

        Returns:
            True if model meets all requirements, False otherwise
        """
        if not self._model_registry:
            # No registry available, cannot validate
            logger.warning("Model registry not available, skipping model requirement validation")
            return True

        # Get model from registry
        model = self._model_registry.get_model(model_id)
        if not model:
            logger.debug(f"Model {model_id} not found in registry")
            return False

        # Extract requirements
        required_caps = requirements.get("required_capabilities", [])
        min_context = requirements.get("min_context_window", 0)
        reasoning_depth = requirements.get("reasoning_depth")

        # Get model data
        capability_scores = model.get("capability_scores", {})
        model_context = model.get("basic_info", {}).get("context_window", 0)

        # Check required capabilities
        for cap in required_caps:
            if not ModelRegistry.meets_capability(model, cap):
                return False

        # Check context window
        if min_context > 0 and model_context < min_context:
            logger.debug(
                f"Model {model_id} does not meet context window requirement: "
                f"{model_context} < {min_context}"
            )
            return False

        # Check reasoning depth
        if reasoning_depth:
            required_reasoning_score = ModelRegistry.REASONING_DEPTH_SCORES.get(
                reasoning_depth, 0.5
            )
            actual_reasoning_score = capability_scores.get("reasoning", 0.0)
            if actual_reasoning_score < required_reasoning_score:
                logger.debug(
                    f"Model {model_id} does not meet reasoning depth requirement: "
                    f"{actual_reasoning_score} < {required_reasoning_score}"
                )
                return False

        return True

    def _registry_is_no_help(self, requirements: Dict[str, Any]) -> bool:
        """Whether the model registry is empty, and there is a model without it. A registry
        with models but none that fits is different: then the requirements are a constraint."""
        registry = self._model_registry
        fallback = requirements.get("suggested_model") or self._default_model
        return bool(fallback) and registry is not None and registry.count_models() == 0

    def _select_best_model(self, requirements: Dict[str, Any], node_id: str) -> Optional[str]:
        """Select the best model based on requirements with fallback logic.

        Implements the following fallback strategy:
        1. Try component-specific suggested_model if specified
        2. Fall back to global configuration suggested_model
        3. Query model registry for best fitting model

        Args:
            requirements: Model requirements dictionary
            node_id: Node ID for logging

        Returns:
            Selected model ID, or None if no suitable model found
        """
        # Step 1: Try component-specific suggested_model
        suggested_model = requirements.get("suggested_model")
        if suggested_model:
            if self._validate_model_requirements(suggested_model, requirements):
                logger.info(f"Node {node_id}: Using component-specific model {suggested_model}")
                return cast("Optional[str]", suggested_model)
            else:
                logger.warning(
                    f"Node {node_id}: Component-specific model {suggested_model} "
                    "does not meet requirements, falling back to global config"
                )

        # Step 2: Fall back to global configuration
        global_model_reqs = self._global_config.get("default_model_requirements", {})
        global_suggested_model = global_model_reqs.get("suggested_model")
        if global_suggested_model:
            if self._validate_model_requirements(global_suggested_model, requirements):
                logger.info(f"Node {node_id}: Using global config model {global_suggested_model}")
                return cast("Optional[str]", global_suggested_model)
            else:
                logger.warning(
                    f"Node {node_id}: Global config model {global_suggested_model} "
                    "does not meet requirements, querying registry for best fit"
                )

        # Step 3: Query model registry for best fit
        if not self._model_registry:
            logger.error(f"Node {node_id}: No model registry available and no valid model found")
            return None

        # Query registry for top models
        top_models = self._model_registry.query_models(
            requirements=requirements, top_n=1, min_score=0.5
        )

        if top_models:
            best_model = top_models[0]
            model_id = best_model.get("model_id")
            match_score = best_model.get("_match_score", 0.0)
            logger.info(
                f"Node {node_id}: Selected best fit model {model_id} "
                f"from registry (match score: {match_score:.2f})"
            )
            return model_id
        else:
            logger.error(f"Node {node_id}: No suitable model found in registry for requirements")
            return None

    def _client_for_model(self, model_id: Optional[str], node_id: str) -> ChatCompletionsClient:
        """The client to send a node using ``model_id`` to.

        1. The client given for the model in ``model_endpoints``
        2. A client for the model's registry ``deployment_config.endpoint_url``
           (``api_type`` ``"openai"`` or missing): derived from the engine's
           client with ``with_options(base_url=...)``, which keeps its API key,
           timeout and retry settings, created on first use and reused for the
           rest of the run. Needs the engine's client to be an ``openai.OpenAI``;
           otherwise the engine's client is used.
        3. The engine's client
        """
        engine_client = self._llm_client
        if engine_client is None:
            raise ValueError(f"Node {node_id} needs a model, but there is no LLM client")
        if not model_id:
            return engine_client
        if model_id in self._model_endpoints:
            return self._model_endpoints[model_id]
        entry = self._model_registry.get_model(model_id) if self._model_registry else None
        deployment = (entry or {}).get("deployment_config")
        if not isinstance(deployment, dict) or not deployment.get("endpoint_url"):
            return engine_client
        url = str(deployment["endpoint_url"])
        if str(deployment.get("api_type") or "openai").lower() != "openai":
            logger.info(
                f"Node {node_id}: endpoint of model {model_id} has api_type "
                f"{deployment['api_type']!r}; using the engine's client"
            )
            return engine_client
        with self._endpoint_lock:
            client = self._endpoint_clients.get(url)
            if client is None:
                if not isinstance(engine_client, (OpenAI, SyncLLMClient)):
                    logger.info(
                        f"Node {node_id}: cannot derive a client for the endpoint of model "
                        f"{model_id} from a {type(engine_client).__name__}; using the "
                        "engine's client"
                    )
                    return engine_client
                client = engine_client.with_options(base_url=url)
                self._endpoint_clients[url] = client
        return client

    def _build_llm_parameters(
        self, agent_config: Dict[str, Any], resolved_config: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Build LLM parameters from agent configuration.

        Extracts execution parameters (temperature, max_tokens, etc.) and
        model_id from the agent configuration to pass to AgentComponent.

        Args:
            agent_config: Raw agent component configuration from node
            resolved_config: Resolved configuration after schema resolution

        Returns:
            Dictionary of LLM parameters including model and execution params
        """
        llm_parameters = {}

        # Extract execution_config (temperature, max_tokens, etc.)
        execution_config = agent_config.get("execution_config", {})
        if execution_config:
            # Copy all execution parameters
            llm_parameters.update(execution_config)
            # The schema calls it stop_sequences; the OpenAI API expects "stop"
            if "stop_sequences" in llm_parameters:
                llm_parameters["stop"] = llm_parameters.pop("stop_sequences")

        # Extract model_id from model_requirements.selected_model if available
        model_reqs = agent_config.get("model_requirements", {})
        selected_model = model_reqs.get("selected_model")
        if selected_model:
            # The selected_model field is set by _select_best_model()
            llm_parameters["model"] = selected_model

        return llm_parameters

    def _resolve_config_templates(self, agent_config: Dict[str, Any], node_id: str) -> None:
        """Resolve ``${...}`` templates in an agent component configuration.

        Templates are allowed for every execution_config value and for
        model_requirements.selected_model, e.g.
        ``"temperature": "${recommend_model.output.recommendation.execution_parameters.temperature}"``.
        A template whose path does not exist falls back to the value in
        global_config.default_execution_config, if any; otherwise the node fails.

        Args:
            agent_config: Agent component configuration (modified in place)
            node_id: The node ID (for error messages)
        Raises:
            DataRoutingError: If a template cannot be resolved
            NodeExecutionError: If a resolved value is not valid for its field
        """
        defaults = self._global_config.get("default_execution_config", {})
        targets = [
            ("execution_config", agent_config.get("execution_config")),
            ("model_requirements", agent_config.get("model_requirements")),
        ]
        resolved_any = False
        for section, values in targets:
            if not isinstance(values, dict):
                continue
            for key, value in list(values.items()):
                if section == "model_requirements" and key != "selected_model":
                    continue
                if not DataRouter.is_template_string(value):
                    continue
                resolved = self._data_router.resolve_template_string(value)
                if resolved is None and section == "execution_config" and key in defaults:
                    resolved = defaults[key]
                if resolved is None:
                    raise DataRoutingError(
                        field_name=f"{section}.{key}",
                        source_path=value,
                        node_id=node_id,
                        reason="Template could not be resolved and no default is configured",
                        workflow_id=self._workflow_id,
                    )
                values[key] = resolved
                resolved_any = True

        if resolved_any:
            self._validate_execution_config(agent_config.get("execution_config", {}), node_id)

    def _validate_execution_config(self, execution_config: Dict[str, Any], node_id: str) -> None:
        """Check resolved execution parameters against the workflow schema.

        Args:
            execution_config: Resolved execution_config
            node_id: The node ID (for error messages)
        Raises:
            NodeExecutionError: If a value violates the schema (type or range)
        """
        try:
            schema = self._schema_resolver.get_workflow_node_property_schema(
                "agent_component", "execution_config"
            )
        except (FileNotFoundError, KeyError, AttributeError):
            return  # No full workflow schema available (e.g. custom schema directory)
        errors = sorted(
            f"{'.'.join(str(p) for p in error.path) or 'execution_config'}: {error.message}"
            for error in Draft7Validator(schema).iter_errors(execution_config)
        )
        if errors:
            raise NodeExecutionError(
                node_id=node_id,
                node_type="task",
                original_error=ValueError(
                    "Invalid execution_config after resolving templates: " + "; ".join(errors)
                ),
                workflow_id=self._workflow_id,
            )

    async def _execute_task_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute a task node using AgentComponent (its requests and tool calls awaited).

        Args:
            node: Task node definition
        Returns:
            NodeExecutionResult with LLM output
        """
        node_id = node.get("node_id", "unknown")
        # Configuration, model selection, schemas and input: blocking work, in a thread
        (
            agent_config,
            model_reqs,
            resolved_config,
            input_data,
            llm_parameters,
            remaining,
            max_tokens,
        ) = await asyncio.to_thread(self._prepare_task_node, node)
        tools = agent_config.get("tools") or []
        memory = self._memory_settings(agent_config)
        toolbox = await self._node_toolbox(node_id, tools, agent_config) if tools else None
        node_fingerprint = fingerprint(
            resolved_config["system_prompt"], resolved_config["output_schema"]
        )
        llm_client, lessons = await asyncio.to_thread(
            lambda: (
                self._client_for_model(model_reqs.get("selected_model"), node_id),
                self._recall(node_id, memory, node_fingerprint),
            )
        )

        # Create AgentComponent
        max_retries = resolved_config.get("max_retries", 3)
        component = AgentComponent(
            input_schema=resolved_config["input_schema"],
            output_schema=resolved_config["output_schema"],
            system_prompt=resolved_config["system_prompt"]
            + self._constraints_prompt()
            + format_prompt(lessons, node_id)
            + _reviewer_note_prompt(),
            llm_client=llm_client,
            llm_parameters=llm_parameters,
            max_retries=max_retries,
            custom_correction_prompt=resolved_config.get("correction_prompt"),
            toolbox=toolbox,
            # Read before each request: the deadline moves while people are asked
            deadline=self._real_deadline,
        )
        # Execute; tokens of failed attempts count toward the budget too
        try:
            output = await _execute_component(component, input_data)
        finally:
            if remaining is not None:
                self._record_tokens(component.get_execution_metadata().total_tokens)
            if memory is not None:
                await asyncio.to_thread(
                    self._remember,
                    node_id,
                    component,
                    node_fingerprint,
                    lessons,
                    node.get("input_mapping") or {},
                )
            await asyncio.to_thread(
                self._log_request,
                component,
                llm_parameters,
                max_tokens,
                resolved_config["system_prompt"],
                toolbox,
            )
        exec_metadata = component.get_execution_metadata()
        # Convert ExecutionMetadata dataclass to dict for storage
        metadata_dict = {
            "attempts": exec_metadata.attempts,
            "confidence": exec_metadata.confidence,
            "validation_errors": exec_metadata.validation_errors,
            "input_valid": exec_metadata.input_valid,
            "output_valid": exec_metadata.output_valid,
            "requires_human_review": exec_metadata.requires_human_review,
            "total_tokens": exec_metadata.total_tokens,
            "execution_time_ms": exec_metadata.execution_time_ms,
        }
        if model_reqs.get("selected_model"):
            metadata_dict["model"] = model_reqs["selected_model"]
        host = endpoint_host(llm_client)
        if host:
            metadata_dict["endpoint_host"] = host
        if toolbox is not None:
            metadata_dict["tool_calls"] = exec_metadata.tool_calls
        return NodeExecutionResult(
            node_id=node_id,
            node_type="task",
            output=output,
            success=True,
            attempts=exec_metadata.attempts,
            confidence=exec_metadata.confidence,
            metadata=metadata_dict,
        )

    def _prepare_task_node(self, node: Dict[str, Any]) -> Tuple[Any, ...]:  # noqa: C901
        """A task node's agent config, model requirements, resolved config, input,
        LLM parameters, tokens left and configured ``max_tokens`` (blocking)."""
        node_id = node.get("node_id", "unknown")
        # Deep copy: defaults, injected parameters and resolved templates must not
        # leak back into the workflow definition (it may be executed again)
        agent_config = copy.deepcopy(node.get("agent_component", {}))

        # Precedence: explicit node config > upstream model recommender
        # (auto-injection, unless switched off) > global_config defaults
        inject = agent_config.get(
            "inject_recommendation",
            self._global_config.get("default_inject_recommendation", True),
        )
        if inject:
            if self._upstream_resolver is not None:
                upstream = self._upstream_resolver(node_id)
            else:
                upstream = list(node.get("dependencies", []))
            self._data_router.inject_execution_parameters(node_id, agent_config, upstream)

        # Apply global configuration defaults
        if self._global_config:
            # Apply default_model_requirements
            default_model_reqs = self._global_config.get("default_model_requirements", {})
            if default_model_reqs:
                node_model_reqs = agent_config.setdefault("model_requirements", {})
                for key, value in default_model_reqs.items():
                    if key not in node_model_reqs:
                        node_model_reqs[key] = value

            # Apply default_execution_config
            default_exec_config = self._global_config.get("default_execution_config", {})
            if default_exec_config:
                node_exec_config = agent_config.setdefault("execution_config", {})
                for key, value in default_exec_config.items():
                    if key not in node_exec_config:
                        node_exec_config[key] = value

            # Apply default_error_handling
            default_error_handling = self._global_config.get("default_error_handling", {})
            if default_error_handling:
                node_error_handling = agent_config.setdefault("error_handling", {})
                for key, value in default_error_handling.items():
                    if key not in node_error_handling:
                        node_error_handling[key] = value

        # Resolve ${...} templates in execution_config / model_requirements
        self._resolve_config_templates(agent_config, node_id)

        # A node with tools needs a model with native function calling
        tools = agent_config.get("tools") or []
        if tools:
            capabilities = agent_config.setdefault("model_requirements", {}).setdefault(
                "required_capabilities", []
            )
            if "function_calling" not in capabilities:
                capabilities.append("function_calling")

        # Validate and select model based on requirements. A model that is
        # already chosen (explicit, injected from a model recommender or
        # resolved from a template) wins; the registry only fills the gap.
        model_reqs = agent_config.get("model_requirements", {})
        if model_reqs.get("selected_model"):
            logger.info(
                f"Node {node_id}: Using selected model {model_reqs['selected_model']} "
                "(explicit, recommended or templated); skipping registry selection"
            )
        elif (
            (model_reqs or not self._default_model)  # one that asks for nothing takes the default
            and self._model_registry
            and not self._registry_is_no_help(model_reqs)
        ):
            # Select the best model based on requirements with fallback logic
            selected_model = self._select_best_model(model_reqs, node_id)

            if selected_model is None:
                # No suitable model found
                raise NodeExecutionError(
                    node_id=node_id,
                    node_type="task",
                    original_error=ValueError(
                        f"No suitable model found for requirements: {model_reqs}"
                    ),
                    workflow_id=self._workflow_id,
                )

            # Update model_requirements with selected model
            model_reqs["selected_model"] = selected_model
            agent_config["model_requirements"] = model_reqs

            logger.info(
                f"Node {node_id}: Model requirement enforcement complete. "
                f"Selected model: {selected_model}"
            )
        elif model_reqs.get("suggested_model"):
            # No registry, or an empty one: use the suggested model (node's, else global) as is
            model_reqs["selected_model"] = model_reqs["suggested_model"]
            logger.info(
                f"Node {node_id}: Using suggested model {model_reqs['selected_model']}; "
                "without a model registry it could not be checked against the "
                "model requirements"
            )
        # Lowest precedence: the engine's default model
        if not model_reqs.get("selected_model") and self._default_model:
            model_reqs = agent_config.setdefault("model_requirements", {})
            model_reqs["selected_model"] = self._default_model

        # Resolve schemas and prompts
        resolved_config = self._schema_resolver.resolve_agent_component_config(
            agent_config, node_id
        )
        # Get input data from router
        input_mapping = node.get("input_mapping", {})
        input_data = self._data_router.route_input(input_mapping, node_id)
        self._record_input(node_id, input_data)

        # Build LLM parameters from execution_config and model selection
        llm_parameters = self._build_llm_parameters(agent_config, resolved_config)
        # No tokens left: don't start the node. Otherwise cap max_tokens at them.
        remaining = self.check_token_budget(node_id)
        self._apply_max_tokens_settings(llm_parameters, node_id)
        max_tokens = llm_parameters.get("max_tokens")
        if remaining is not None:
            llm_parameters["max_tokens"] = (
                remaining if max_tokens is None else min(max_tokens, remaining)
            )

        return (
            agent_config,
            model_reqs,
            resolved_config,
            input_data,
            llm_parameters,
            remaining,
            max_tokens,
        )

    def _apply_max_tokens_settings(self, llm_parameters: Dict[str, Any], node_id: str) -> None:
        """Set ``max_tokens`` to the engine's override, at most the model's output
        limit where one is known, or to its default if there is none (blocking)."""
        override, default = self._limits.max_tokens_override, self._limits.default_max_tokens
        if override:
            limit = self._output_limit(llm_parameters.get("model"), node_id)
            if limit and limit < override:
                logger.info(
                    f"Node {node_id}: max_tokens override {override} lowered "
                    f"to the output limit of {llm_parameters['model']}, {limit}"
                )
            llm_parameters["max_tokens"] = min(override, limit or override)
        elif default and llm_parameters.get("max_tokens") is None:
            llm_parameters["max_tokens"] = default

    def _output_limit(self, model_id: Optional[str], node_id: str) -> Optional[int]:
        """The most output tokens of a model: the model registry's
        ``constraints.max_tokens_limit``, else what its server reports; None if
        neither says (never an assumed limit)."""
        if not model_id:
            return None
        entry = self._model_registry.get_model(model_id) if self._model_registry else None
        limit = ((entry or {}).get("constraints") or {}).get("max_tokens_limit")
        if isinstance(limit, int) and limit > 0:
            return limit
        endpoint = client_endpoint(self._client_for_model(model_id, node_id))
        return reported_max_tokens(*endpoint, model_id) if endpoint else None
