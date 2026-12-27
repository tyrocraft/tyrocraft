"""How to write a workflow definition, topic by topic, for agents that write one over MCP.

The texts are the sections of the reference page (``docs/workflow_definition_schema.md``) and the
schemas those the validator uses, so they fit the installed version.
"""

import json
import re
from functools import cache
from pathlib import Path
from typing import Any, Dict, List, Tuple

_PACKAGE = Path(__file__).parent
_PAGE = _PACKAGE / "docs" / "workflow_definition_schema.md"
_SCHEMAS = _PACKAGE / "schemas" / "common" / "workflow.json"

#: Each topic: what it is about, its sections of the page, and its schemas
TOPICS: Dict[str, Tuple[str, Tuple[str, ...], Tuple[str, ...]]] = {
    "structure": (
        "the parts of a definition, its input and output",
        ("Root Properties", "Workflow Input/Output", "Execution Strategies"),
        ("workflow_node",),
    ),
    "task": ("a step a model does", ("Task Node",), ("agent_component_config",)),
    "models": (
        "which model a task gets, its parameters and prompt",
        ("AgentComponent Configuration",),
        ("node_model_requirements", "node_execution_config", "prompt_source"),
    ),
    "tool": ("one call of an MCP tool, without a model", ("Tool Node",), ("tool_config",)),
    "human": (
        "a question to a person, who approves, edits or rejects",
        ("Human Node",),
        ("human_config", "human_action"),
    ),
    "function": ("a function of the application", ("Function Node",), ("function_config",)),
    "conditional": ("one of two branches", ("Conditional Node",), ("conditional_config",)),
    "switch": ("one of several branches", ("Switch Node",), ("switch_config",)),
    "loop": ("steps that repeat", ("Loop Node",), ("loop_config",)),
    "group": ("steps that belong together", ("Group Node",), ()),
    "aggregator": ("results put together", ("Aggregator Node",), ("aggregation_config",)),
    "workflow": ("another workflow as a step", ("Workflow Node",), ("workflow_config",)),
    "data": (
        "how values get from step to step",
        ("Data Flow",),
        ("input_mapping", "output_mapping"),
    ),
    "schemas": ("JSON schemas: inline or in files", ("Schema References",), ("schema_source",)),
    "errors": ("retries, fallbacks, optional steps", ("Error Handling",), ()),
    "limits": ("timeouts, budgets, parallel steps", ("Global Configuration",), ()),
}

OVERVIEW = """A workflow is a JSON object: what goes in (`workflow_input.schema`), what comes out
(`workflow_output.schema`), and `nodes`, the steps. Each node has a `node_id`, a `node_type`,
the `dependencies` it waits for, and an `input_mapping` that says where its input comes from:
`workflow_input.<field>` or `<node_id>.output.<field>`. A node whose output is the workflow's has
`output_mapping.is_workflow_output: true`.

To write one: read the topics of the node types you need, then `data`. Look up tools with
get_available_tools and models with get_available_models. Check with validate_workflow, try with
dry_run_workflow (no model, no person, placeholders as answers), then save_workflow.

`example` is a whole workflow: a task, a tool and a person's approval."""


@cache
def _sections() -> Dict[str, str]:
    """The page's sections by their heading, each with its subsections."""
    text = _PAGE.read_text(encoding="utf-8")
    heads: List[Tuple[int, int, str]] = []
    fenced = False
    position = 0
    for line in text.splitlines(keepends=True):
        fenced ^= line.lstrip().startswith("```")
        found = re.match(r"(#+) (.+)", line) if not fenced else None
        if found:
            heads.append((position, len(found.group(1)), found.group(2).strip()))
        position += len(line)
    sections: Dict[str, str] = {}
    for index, (start, level, title) in enumerate(heads):
        end = next((s for s, deeper, _ in heads[index + 1 :] if deeper <= level), len(text))
        sections.setdefault(title, text[start:end].strip())
    return sections


def example() -> Dict[str, Any]:
    """A small whole workflow with a task, a tool and a human node."""
    text = (_PACKAGE / "docs" / "guide_example.json").read_text(encoding="utf-8")
    return dict(json.loads(text))


def guide(topic: str = "overview") -> Dict[str, Any]:
    """A topic's ``text`` and ``schema``; the overview has the list of ``topics`` and an
    ``example`` instead.

    Raises:
        KeyError: No such topic
    """
    if topic == "overview":
        topics = {name: about for name, (about, _, _) in TOPICS.items()}
        return {"topic": topic, "text": OVERVIEW, "topics": topics, "example": example()}
    _, titles, names = TOPICS[topic]
    definitions = json.loads(_SCHEMAS.read_text(encoding="utf-8"))
    schema = {name: _definition(definitions, name) for name in names}
    text = "\n\n".join(_sections()[title] for title in titles)
    return {"topic": topic, "text": text, **({"schema": schema} if schema else {})}


def _definition(document: Dict[str, Any], name: str) -> Any:
    return next(
        d[name]
        for d in (document.get("$defs"), document.get("definitions"), document)
        if d and name in d
    )
