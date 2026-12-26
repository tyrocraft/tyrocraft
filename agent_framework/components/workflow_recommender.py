"""Workflow Recommender component implementation.

This component chooses the existing workflows that a new workflow should run as steps.
"""

from agent_framework.core.prebuilt_agent_component import BundledComponent


class WorkflowRecommender(BundledComponent):
    """Finds the available workflows that do a part of a task, before the task is planned.

    The TaskDecomposer then plans steps that run them.

    Input Schema: workflow_recommender_input_schema
    Output Schema: workflow_recommender_output_schema

    Example:
        >>> recommender = WorkflowRecommender(llm_client)
        >>> result = recommender.execute({
        ...     "task_description": "Clarify the request, then write an offer for it",
        ...     "available_workflows": [{
        ...         "workflow": "clarify.json",
        ...         "name": "Clarify a request",
        ...         "description": "Asks the customer until the request is complete",
        ...         "input_fields": {"request": "string"},
        ...         "output_fields": {"clarified_request": "string"},
        ...     }],
        ... })
        >>> result["recommendations"]
        [{'workflow': 'clarify.json', 'reason': 'It clarifies the request'}]
    """

    component_name = "workflow_recommender"
