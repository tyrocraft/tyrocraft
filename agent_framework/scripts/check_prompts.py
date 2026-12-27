"""Check the workflow builder's prompts with a real model, after a change of one.

    python -m agent_framework.scripts.check_prompts --base-url http://localhost:8000/v1 --model NAME

Has a few typical workflows built and judges each with code, not by its words: is it valid,
does its dry run succeed, has it the steps the task needs, and how many answers and tokens did
it take. Prints the numbers as a Markdown table, to compare with those before the change. Models
vary: run it twice before you conclude something from a small difference. The API key comes from
the variable ``OPENAI_API_KEY``; a build takes a minute or more per task.
"""

import argparse
import os
import sys
import time
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, List, Optional, Sequence

from agent_framework.application.context import BUNDLED_MCP_CONFIG
from agent_framework.application.runs import given_task
from agent_framework.core import WorkflowEngine, WorkflowStatusLogger
from agent_framework.core.mcp_tools import load_mcp_config
from agent_framework.core.nosql_engine import open_store
from agent_framework.core.schema_loader import SchemaLoader
from agent_framework.core.schema_resolver import SchemaResolver
from agent_framework.dry_run import DryRunClient, full_instance


@dataclass(frozen=True)
class Task:
    """What to build, and the node types it needs: one of each set."""

    name: str
    description: str
    needs: Sequence[FrozenSet[str]]


BRANCH = frozenset({"conditional", "switch"})
TASKS = (
    Task(
        "Sequence",
        "Takes a customer's review as text. First list the problems it mentions, then write a "
        "polite answer of at most 100 words that addresses each of them. Returns the answer.",
        [frozenset({"task"})],
    ),
    Task(
        "Branch",
        "Takes a support request as text. Decide whether it is urgent. For an urgent one write a "
        "short alert for the team on duty, for any other one a friendly confirmation of receipt. "
        "Returns the text that was written.",
        [BRANCH],
    ),
    Task(
        "Loop",
        "Takes a list of product descriptions. For each of them write a slogan of at most eight "
        "words. Returns the list of slogans in the same order.",
        [frozenset({"loop"})],
    ),
    Task(
        "Approval",
        "Takes the notes of a meeting as text. Draft a summary for customers. A person has to "
        "approve, edit or reject the draft before it is returned.",
        [frozenset({"human"})],
    ),
    Task(
        "Tool",
        "Takes a net price and a tax rate in percent. Calculate the gross price exactly with the "
        "calculator tool, not with a model. Returns the gross price.",
        [frozenset({"tool"})],
    ),
)
COLUMNS = ("task", "valid", "dry run", "steps", "answers", "tokens", "seconds", "problem")


def check(engine: WorkflowEngine, status: WorkflowStatusLogger, task: Task) -> Dict[str, Any]:
    """One row of the table."""
    started = time.monotonic()
    problem = ""
    definition = None
    run_id = f"check-{task.name}"
    try:
        built = engine.build(given_task(task.name, task.description, []), run_id=run_id)
        definition = (built.output or {}).get("workflow_definition")
        problem = built.error or ""
    except Exception as e:  # one task that fails doesn't end the check
        problem = f"{type(e).__name__}: {e}"
    row: Dict[str, Any] = {"task": task.name, "seconds": round(time.monotonic() - started)}
    nodes = status.get_node_runs(run_id)
    row["answers"] = sum(node.attempts or 0 for node in nodes)
    row["tokens"] = sum(node.total_tokens or 0 for node in nodes)
    if definition:
        row["valid"], errors = engine.validate(definition)
        types = {node.get("node_type") for node in definition.get("nodes", [])}
        row["steps"] = all(types & wanted for wanted in task.needs)
        problem = problem or "; ".join(errors)
        if row["valid"]:
            tried = _dry_run(definition)
            row["dry run"] = tried is None
            problem = problem or tried or ""
    row["problem"] = " ".join(problem.split())[:120].replace("|", "/")
    return row


def _dry_run(definition: Dict[str, Any]) -> Optional[str]:
    """Why the dry run failed, or None."""
    source = definition["workflow_input"]
    resolver = SchemaResolver(SchemaLoader())
    given = (source.get("examples") or [None])[0] or full_instance(
        resolver.resolve_schema(source["schema"], node_id="workflow_input")
    )
    engine = WorkflowEngine(DryRunClient(), mcp_servers=load_mcp_config(BUNDLED_MCP_CONFIG))
    result = engine.execute(definition, given)
    return None if result.success else result.error or "it failed"


def table(rows: Sequence[Dict[str, Any]]) -> str:
    """The rows as Markdown, with a last one of the sums."""

    def cell(value: Any) -> str:
        if isinstance(value, bool):
            return "yes" if value else "NO"
        return "–" if value is None else str(value)

    total: Dict[str, Any] = {
        "task": "all",
        **{key: sum(row[key] for row in rows) for key in ("answers", "tokens", "seconds")},
        **{
            key: f"{sum(bool(row.get(key)) for row in rows)}/{len(rows)}"
            for key in ("valid", "dry run", "steps")
        },
        "problem": "",
    }
    lines = [COLUMNS, ["---"] * len(COLUMNS)]
    lines += [[cell(row.get(key)) for key in COLUMNS] for row in [*rows, total]]
    return "\n".join(f"| {' | '.join(line)} |" for line in lines)


def main(argv: Optional[Sequence[str]] = None, client: Any = None) -> int:
    """Exit code 1 if a workflow isn't valid, fails its dry run or lacks a step it needs."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--base-url", help="OpenAI-compatible endpoint (default: OpenAI's)")
    parser.add_argument("--model", required=True, help="The model that builds and is built with")
    parser.add_argument(
        "--only",
        action="append",
        choices=[t.name for t in TASKS],
        help="Just this task (repeatable)",
    )
    args = parser.parse_args(argv)
    if client is None:
        from openai import OpenAI

        key = os.environ.get("OPENAI_API_KEY", "not-needed")
        client = OpenAI(base_url=args.base_url, api_key=key)
    status = WorkflowStatusLogger(store=open_store())
    engine = WorkflowEngine(
        client,
        default_model=args.model,
        mcp_servers=load_mcp_config(BUNDLED_MCP_CONFIG),
        status_logger=status,
    )
    rows: List[Dict[str, Any]] = []
    for task in TASKS:
        if not args.only or task.name in args.only:
            print(f"Building: {task.name} …", file=sys.stderr, flush=True)
            rows.append(check(engine, status, task))
    print(table(rows))
    return int(not all(row.get("dry run") and row.get("steps") for row in rows))


if __name__ == "__main__":
    sys.exit(main())
