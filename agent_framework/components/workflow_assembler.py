"""Workflow Assembler component implementation.

This component assembles complete workflow definitions from the outputs
of all upstream pipeline components.
"""

from agent_framework.core.prebuilt_agent_component import BundledComponent


class WorkflowAssembler(BundledComponent):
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

    component_name = "workflow_assembler"
