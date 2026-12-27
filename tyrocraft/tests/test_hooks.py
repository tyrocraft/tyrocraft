"""Test hooks module for workflow lifecycle hooks testing.

This module provides hook functions for testing workflow lifecycle hooks.
It tracks all hook calls for verification in tests.
"""

# Global list to track hook calls
hook_calls = []


def reset_hook_calls():
    """Reset the hook calls list."""
    global hook_calls
    hook_calls = []


def on_start(context: dict):
    """Hook called at workflow start.

    Args:
        context: Dict containing workflow_id, workflow_input, timestamp
    """
    global hook_calls
    hook_calls.append(("on_start", context))


def on_complete(context: dict):
    """Hook called at workflow completion.

    Args:
        context: Dict containing workflow_id, result, execution_time_ms, nodes_executed,
                 nodes_failed, timestamp
    """
    global hook_calls
    hook_calls.append(("on_complete", context))


def on_error(context: dict):
    """Hook called when workflow encounters an error.

    Args:
        context: Dict containing workflow_id, error, error_type, execution_time_ms, timestamp
    """
    global hook_calls
    hook_calls.append(("on_error", context))


def on_node_start(context: dict):
    """Hook called before node execution.

    Args:
        context: Dict containing node_id, node_type, workflow_id, timestamp
    """
    global hook_calls
    hook_calls.append(("on_node_start", context))


def on_node_complete(context: dict):
    """Hook called after successful node execution.

    Args:
        context: Dict containing node_id, node_type, workflow_id, output,
                 execution_time_ms, success, timestamp
    """
    global hook_calls
    hook_calls.append(("on_node_complete", context))


def on_node_error(context: dict):
    """Hook called when node execution fails.

    Args:
        context: Dict containing node_id, node_type, workflow_id, error,
                 error_type, execution_time_ms, timestamp
    """
    global hook_calls
    hook_calls.append(("on_node_error", context))
