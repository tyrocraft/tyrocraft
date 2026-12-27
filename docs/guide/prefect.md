# Orchestrating Workflows with Prefect

Prefect adds scheduling, monitoring and distributed execution around workflow runs: run `engine.execute()` inside a Prefect task.

```python
from prefect import flow, task
from prefect.task_runners import ConcurrentTaskRunner
from agent_framework.core import WorkflowEngine

# Initialize engine once: it can execute several runs at the same time (bundled schemas and prompts are used by default)
engine = WorkflowEngine(
    llm_client=get_llm_client(),  # Your LLM client factory
    model_registry_path="./data/model_registry.db"
)

@task(retries=2, retry_delay_seconds=30)
def execute_agent_workflow(workflow_path: str, workflow_input: dict) -> dict:
    """Execute an agent workflow as a Prefect task."""
    import json

    with open(workflow_path) as f:
        workflow = json.load(f)

    result = engine.execute(workflow, workflow_input)

    if not result.success:
        raise RuntimeError(f"Workflow failed: {result.error}")

    return {
        "output": result.output,
        "execution_time_ms": result.execution_time_ms,
        "nodes_executed": result.nodes_executed
    }

@flow(name="feedback-analysis-pipeline", task_runner=ConcurrentTaskRunner())
def feedback_pipeline(feedback_batch: list[dict]):
    """Orchestrate feedback analysis with Prefect."""
    from datetime import datetime

    # Execute the agent workflow
    result = execute_agent_workflow(
        workflow_path="./workflows/customer_feedback_pipeline.json",
        workflow_input={
            "feedback_items": feedback_batch,
            "analysis_focus": ["product", "support", "pricing"],
            "report_format": "detailed"
        }
    )

    # Log results to Prefect
    print(f"Analyzed {len(feedback_batch)} items in {result['execution_time_ms']:.0f}ms")

    return result

# Schedule with Prefect
if __name__ == "__main__":
    from prefect.deployments import Deployment
    from prefect.server.schemas.schedules import CronSchedule

    deployment = Deployment.build_from_flow(
        flow=feedback_pipeline,
        name="daily-feedback-analysis",
        schedule=CronSchedule(cron="0 6 * * *"),  # Daily at 6 AM
        parameters={"feedback_batch": []}  # Override at runtime
    )
    deployment.apply()
```

**Prefect integration benefits:**

- **Scheduling**: Cron-based or interval scheduling for recurring workflows
- **Monitoring**: Real-time visibility into workflow execution status
- **Retries**: Automatic retry with exponential backoff on failures
- **Concurrency**: Parallel execution of independent workflow instances
- **Logging**: Centralized logging and artifact storage
- **Notifications**: Alerts on workflow success/failure
