"""Workflow Assembler component implementation.

This component assembles complete workflow definitions from the outputs
of all upstream pipeline components.
"""

from typing import Any, Dict, Optional

from agent_framework.core import (
    ChatCompletionsClient,
    PrebuiltAgentComponent,
    PromptLoader,
    SchemaLoader,
)


class WorkflowAssembler(PrebuiltAgentComponent):
    """Assembles complete workflow definitions from pipeline component outputs.

    The WorkflowAssembler is the final component in the workflow builder pipeline.
    It receives outputs from all upstream components and synthesizes them into
    a complete, executable workflow definition that conforms to the
    workflow_definition_schema.

    Pipeline Position:
        Task Clarifier → Task Decomposer → Data Contract Designer →
        Loop over subtasks: Method Recommender → Prompt Builder (switch) →
        Model Recommender → [Workflow Assembler]

    The component:
    - Validates completeness of all upstream outputs
    - Determines optimal execution strategy (sequential, parallel, dag, single_task)
    - Constructs workflow input/output schemas from data contracts
    - Creates fully-configured task nodes for each subtask
    - Sets up proper data flow mappings between nodes
    - Configures global workflow settings
    - Generates an assembly report with decisions and warnings

    Input Schema: workflow_assembler_input_schema
        - workflow_context: Contains task_decomposer_output, data_contract_designer_output
        - subtask_packages: Array of packages with method_recommendation,
          prompt_builder_output, and model_recommendation for each subtask
        - assembly_options: Optional configuration for the assembly

    Output Schema: workflow_assembler_output_schema
        - workflow_definition: Complete workflow ready for WorkflowEngine
        - assembly_report: Decisions, warnings, and complexity estimates
        - metadata: Assembly timestamp, confidence, review recommendations

    Example:
        >>> assembler = WorkflowAssembler(llm_client)
        >>>
        >>> input_data = {
        ...     "workflow_context": {
        ...         "workflow_id": "customer_feedback_analysis",
        ...         "task_decomposer_output": {...},
        ...         "data_contract_designer_output": {...}
        ...     },
        ...     "subtask_packages": [
        ...         {
        ...             "subtask_id": "subtask_1",
        ...             "method_recommendation": {...},
        ...             "prompt_builder_output": {...},
        ...             "model_recommendation": {...}
        ...         }
        ...     ],
        ...     "assembly_options": {
        ...         "workflow_name": "Customer Feedback Pipeline",
        ...         "version": "1.0.0"
        ...     }
        ... }
        >>>
        >>> result = assembler.execute(input_data)
        >>> workflow_def = result["workflow_definition"]
        >>> print(f"Created workflow: {workflow_def['workflow_name']}")
        >>> print(f"Nodes: {len(workflow_def['nodes'])}")
        >>> print(f"Confidence: {result['metadata']['confidence']}")
    """

    def __init__(
        self,
        llm_client: ChatCompletionsClient,
        schema_loader: Optional[SchemaLoader] = None,
        prompt_loader: Optional[PromptLoader] = None,
        max_retries: int = 3,
        llm_parameters: Optional[Dict[str, Any]] = None,
    ):
        """Initialize the WorkflowAssembler.

        Args:
            llm_client: LLM client (OpenAI-compatible interface)
            schema_loader: SchemaLoader instance for loading pre-built schemas
            prompt_loader: PromptLoader instance for loading pre-built prompts
            max_retries: Maximum retry attempts (default: 3)
            llm_parameters: LLM parameters for each request, including the
                ``"model"`` to call (required to execute)
        """
        super().__init__(
            component_name="workflow_assembler",
            schema_loader=schema_loader,
            prompt_loader=prompt_loader,
            llm_client=llm_client,
            max_retries=max_retries,
            llm_parameters=llm_parameters,
        )
