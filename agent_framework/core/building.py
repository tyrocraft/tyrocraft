"""WorkflowBuilding: runs of the prebuilt workflow builder, and what the builder chooses from."""

import asyncio
from typing import TYPE_CHECKING, Any, Dict, List, Optional, cast

from .availability import Available, available_models, available_tools, uses_available
from .builder_workflows import check_offer, has_tools, workflow_record
from .schema_resolver import SchemaResolver
from .status_logger import report_status_async
from .workflow_exceptions import WorkflowError

if TYPE_CHECKING:
    from .workflow_engine import WorkflowEngine, WorkflowExecutionResult


class WorkflowBuilding:
    """The part of a :class:`WorkflowEngine` that builds workflows."""

    def __init__(self, engine: "WorkflowEngine"):
        self._engine = engine

    def build(
        self,
        task_clarifier_output: Dict[str, Any],
        timeout_seconds: Optional[float],
        available_models: Optional[List[Dict[str, Any]]],
        run_id: Optional[str],
        execution_plan: Optional[Dict[str, Any]],
        without_model: bool,
    ) -> "WorkflowExecutionResult":
        """See :meth:`WorkflowEngine.build`."""
        from . import get_workflow_builder_definition

        builder = get_workflow_builder_definition()
        self._engine._validate_llm_client(builder)
        if available_models is None:
            available_models = self.models()
        if not available_models:
            raise WorkflowError(
                "No models available for the model recommender: pass available_models "
                "to build(), configure a non-empty model registry (model_registry_path), "
                "a server that lists its models or a default_model"
            )
        tools = self.tools()
        result = self._engine.execute(
            workflow_definition=builder,
            workflow_input={
                "task_clarifier_output": task_clarifier_output,
                **({"execution_plan": execution_plan} if execution_plan else {}),
                **({"without_model": True} if without_model else {}),
            },
            timeout_seconds=timeout_seconds,
            run_id=run_id,
            available={
                "models": available_models,
                "tools": tools,
                "workflows": self.workflows(tools),
            },
        )
        assembled = result.node_results.get("assemble")
        if not result.success and assembled is not None and assembled.output:
            result.output = assembled.output  # the invalid definition and its errors
        return result

    def models(self) -> List[Dict[str, Any]]:
        """The models :meth:`build` chooses from by default (see
        :func:`~agent_framework.core.availability.available_models`)."""
        return available_models(
            self._engine._llm_client, self._engine._model_registry_path, self._engine._default_model
        )

    def tools(self) -> List[Dict[str, Any]]:
        """Every tool of the engine's MCP servers, as tool selector candidates.

        Raises:
            WorkflowError: If a server cannot be reached or there are too many tools
        """
        return available_tools(self._engine._mcp_servers)

    def workflows(self, tools: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
        """The ``builder_workflows`` as records (see
        :mod:`~agent_framework.core.builder_workflows`); ``tools``: the available tools, if known.

        Raises:
            WorkflowError: One can't be offered, there are too many, or the tools they
                call can't be discovered
        """
        if len(self._engine._builder_workflows) > self._engine._max_builder_workflows:
            raise WorkflowError(
                f"{len(self._engine._builder_workflows)} workflows are offered to the workflow builder; "
                f"a run takes at most {self._engine._max_builder_workflows}. Offer fewer, or raise "
                "max_builder_workflows."
            )
        offered = {}
        for file in self._engine._builder_workflows:
            if problem := self.offer_problem(file):
                raise WorkflowError(
                    f"The workflow '{file}' can't be offered to the workflow builder: {problem}"
                )
            offered[file] = self._engine._load_workflow({"workflow": file})
        if tools is None and any(
            has_tools(d, self._engine._load_workflow) for d in offered.values()
        ):
            tools = self.tools()
        resolver = SchemaResolver(self._engine._schema_loader, self._engine._prompt_loader)
        return [
            workflow_record(file, definition, self._engine._load_workflow, resolver, tools)
            for file, definition in offered.items()
        ]

    def offer_problem(self, file: str) -> Optional[str]:
        """Why the workflow in ``file`` can't be one of the ``builder_workflows`` (None: it can)."""
        try:
            definition = self._engine._load_workflow({"workflow": file})
            valid, errors = self._engine.validate(definition)
            if not valid:
                return f"it is invalid: {'; '.join(errors)}"
            check_offer(
                definition, SchemaResolver(self._engine._schema_loader, self._engine._prompt_loader)
            )
        except WorkflowError as e:
            return str(e)
        return None

    async def run_available(
        self, workflow_definition: Dict[str, Any], given: Optional[Available]
    ) -> Optional[Available]:
        """The models, tools and workflows a run that uses them chooses from (None for one
        that doesn't): those it kept when it started, if it resumes; else ``given``, and
        each other kind it uses determined now, then kept.

        Raises:
            WorkflowError: The run uses the models and there are none, or the tools or
                workflows cannot be discovered
        """
        kinds = uses_available(workflow_definition, self._engine._schema_resolver.resolve_schema)
        if not kinds:
            return None
        checkpoints = self._engine._checkpoints
        if checkpoints is not None:
            kept = await report_status_async(checkpoints.available, self._engine._run_id)
            if kept is not None and kinds <= kept.keys():
                return cast(Available, kept)
            # A changed workflow that resumes a run may use a kind that one didn't
            given = cast(Available, {**(given or {}), **(kept or {})})
        result: Available = {kind: list(records) for kind, records in (given or {}).items()}
        if "models" in kinds and "models" not in result:
            result["models"] = await asyncio.to_thread(self.models)
        if "tools" in kinds and "tools" not in result:
            result["tools"] = await asyncio.to_thread(self.tools)
        if "workflows" in kinds and "workflows" not in result:
            result["workflows"] = await asyncio.to_thread(self.workflows, result.get("tools"))
        if "models" in kinds and not result["models"]:
            raise WorkflowError(
                "No models available: set a default model, a model registry or a base URL "
                "that serves models"
            )
        if checkpoints is not None:
            await report_status_async(checkpoints.save_available, self._engine._run_id, result)
        return result
