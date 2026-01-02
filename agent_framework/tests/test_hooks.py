"""Test hooks for lifecycle hook testing.

This module provides hook functions for testing workflow lifecycle hooks.
"""

# Track all hook calls for testing
hook_calls = []


def reset_hook_calls():
    """Reset the hook calls list."""
    global hook_calls
    hook_calls = []


def on_start(context):
    """Hook called when workflow starts."""
    hook_calls.append(("on_start", context.copy()))


def on_complete(context):
    """Hook called when workflow completes successfully."""
    hook_calls.append(("on_complete", context.copy()))


def on_error(context):
    """Hook called when workflow encounters an error."""
    hook_calls.append(("on_error", context.copy()))


def on_node_start(context):
    """Hook called when a node starts."""
    hook_calls.append(("on_node_start", context.copy()))


def on_node_complete(context):
    """Hook called when a node completes successfully."""
    hook_calls.append(("on_node_complete", context.copy()))


def on_node_error(context):
    """Hook called when a node encounters an error."""
    hook_calls.append(("on_node_error", context.copy()))


def failing_hook(context):
    """Hook that always fails."""
    raise ValueError("Hook intentionally failed for testing")
