#!/usr/bin/env python3
"""
Example usage of WorkflowEngine.build() method.

This example demonstrates how to use the build method to create
a workflow definition from task_clarifier output.
"""

import os

from openai import OpenAI

from agent_framework.core import WorkflowEngine


def create_engine() -> WorkflowEngine:
    """Create a WorkflowEngine backed by an OpenAI-compatible endpoint.

    Configure the endpoint with environment variables, e.g. for a local vLLM server:
        OPENAI_BASE_URL=http://localhost:8000/v1 OPENAI_API_KEY=dummy
    """
    client = OpenAI(
        base_url=os.environ.get("OPENAI_BASE_URL", "http://localhost:8000/v1"),
        api_key=os.environ.get("OPENAI_API_KEY", "not-needed-for-local-servers"),
    )
    return WorkflowEngine(llm_client=client)


def example_simple_build():
    """Simple example showing the basic usage of the build method."""
    # Create a workflow engine instance
    engine = create_engine()

    # Example task_clarifier_output
    # In a real scenario, this would come from a task clarification workflow
    task_clarifier_output = {
        "task_specification": {
            "task_name": "Email Sentiment Analysis",
            "task_description": "Analyze customer support emails for sentiment and urgency",
            "domain": "customer-support",
            "operation_type": "analysis",
            "context": {
                "background": "Customer support team needs automated sentiment analysis",
                "constraints": ["Must handle multiple languages", "Real-time processing preferred"],
                "success_criteria": ["95% accuracy", "Sub-second response time"]
            }
        },
        "metadata": {
            "clarification_version": "1.0",
            "timestamp": "2026-01-03T00:00:00Z"
        }
    }

    # Build a new workflow from the task clarifier output
    result = engine.build(task_clarifier_output)

    # Check if the build was successful
    if result.success:
        print("✅ Workflow built successfully!")

        # Extract the workflow definition
        # The workflow definition is nested in the output
        validated_workflow = result.output.get('validated_workflow', {})
        workflow_definition = validated_workflow.get('workflow_definition', {})

        print(f"\nWorkflow ID: {workflow_definition.get('workflow_id')}")
        print(f"Workflow Name: {workflow_definition.get('workflow_name')}")
        print(f"Nodes: {len(workflow_definition.get('nodes', []))}")

        # You can now save this workflow definition for later execution
        # For example, save to a JSON file:
        # import json
        # with open('my_workflow.json', 'w') as f:
        #     json.dump(workflow_definition, f, indent=2)

        return workflow_definition
    else:
        print(f"❌ Workflow build failed: {result.error}")
        return None


def example_build_with_timeout():
    """Example showing how to use the build method with custom timeout."""
    engine = create_engine()

    task_clarifier_output = {
        "task_specification": {
            "task_name": "Document Summarization",
            "task_description": "Summarize long technical documents",
        },
        "metadata": {}
    }

    # Build with custom timeout (in seconds)
    result = engine.build(
        task_clarifier_output=task_clarifier_output,
        timeout_seconds=600  # 10 minutes
    )

    return result


def example_build_and_execute():
    """Example showing how to build a workflow and then execute it."""
    engine = create_engine()

    # Step 1: Build the workflow
    task_clarifier_output = {
        "task_specification": {
            "task_name": "Data Validation",
            "task_description": "Validate user input data",
        },
        "metadata": {}
    }

    build_result = engine.build(task_clarifier_output)

    if build_result.success:
        # Extract the workflow definition
        validated_workflow = build_result.output.get('validated_workflow', {})
        new_workflow_definition = validated_workflow.get('workflow_definition', {})

        print("✅ Workflow built!")

        # Step 2: Execute the newly built workflow
        # (This would require proper LLM client setup and workflow input)
        # workflow_input = {"data": "some input data"}
        # execution_result = engine.execute(
        #     workflow_definition=new_workflow_definition,
        #     workflow_input=workflow_input
        # )

        return new_workflow_definition
    else:
        print(f"❌ Build failed: {build_result.error}")
        return None


if __name__ == '__main__':
    print("=" * 70)
    print("WorkflowEngine.build() Usage Examples")
    print("=" * 70)

    print("\n📝 Example 1: Simple Build")
    print("-" * 70)
    # Note: This will fail without a proper LLM client configured
    # but demonstrates the API usage
    try:
        workflow = example_simple_build()
    except Exception as e:
        print(f"⚠️  Build failed (is an LLM server running at OPENAI_BASE_URL?): {type(e).__name__}")
        print("   Set OPENAI_BASE_URL / OPENAI_API_KEY to point at your server")

    print("\n" + "=" * 70)
    print("\n✨ Key Points:")
    print("1. The build() method takes task_clarifier_output as input")
    print("2. It returns a WorkflowExecutionResult")
    print("3. The new workflow definition is in result.output['validated_workflow']['workflow_definition']")
    print("4. You can save the workflow definition and execute it later")
    print("5. Point OPENAI_BASE_URL at an OpenAI-compatible server (vLLM, SGlang, ...)")
