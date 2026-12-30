"""Check with a real model whether learning helps, on test cases and under equal conditions.

    python -m tyrocraft.scripts.check_lessons --base-url http://localhost:8000/v1 --model NAME

The model learns from the training cases, then the test cases run without and with those
lessons, and code judges the answers (:mod:`tyrocraft.application.evaluation`). Writes
``report.md`` and ``report.json`` to ``--out``. The same command goes on after an interruption.
The API key comes from the variable ``OPENAI_API_KEY``. How to read the report:
``docs/guide/evaluation.md``. ``--evaluate improvements``: whether what the improvement workflow
suggests helps, instead of the lessons.
"""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, List, Optional, Sequence

from tyrocraft.application.errors import ApplicationError
from tyrocraft.application.evaluation import (
    BUNDLED_CASES,
    DEFAULT_REPEAT,
    IMPROVEMENTS,
    LESSONS,
    Evaluation,
    as_markdown,
    load_case_sets,
)
from tyrocraft.application.evaluation_improvements import ImprovementEvaluation
from tyrocraft.core.llm_client import openai_client
from tyrocraft.core.nosql_engine import open_store


def main(argv: Optional[Sequence[str]] = None, client: Any = None) -> int:
    """Exit code 0: there is a complete report, whatever its answer; 1: there is none yet."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--base-url", help="OpenAI-compatible endpoint (default: OpenAI's)")
    parser.add_argument("--model", required=True, help="The model of steps that name none")
    parser.add_argument(
        "--cases", type=Path, default=BUNDLED_CASES, help="Folder with cases (default: bundled)"
    )
    parser.add_argument(
        "--evaluate",
        choices=(LESSONS, IMPROVEMENTS),
        default=LESSONS,
        help="lessons (default), or the improvement workflow's suggestions",
    )
    parser.add_argument("--only", action="append", default=[], help="Just this set (repeatable)")
    parser.add_argument(
        "--repeat",
        type=int,
        default=DEFAULT_REPEAT,
        help=f"Runs per test case and side ({DEFAULT_REPEAT})",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("lessons-check"),
        help="Folder for the report and the data to go on with (lessons-check)",
    )
    parser.add_argument("--compare", type=Path, help="An earlier report.json to compare with")
    args = parser.parse_args(argv)
    try:
        earlier = _earlier(args.compare)
        case_sets = load_case_sets(args.cases, args.only)
        if client is None:
            key = os.environ.get("OPENAI_API_KEY", "not-needed")
            client = openai_client(args.base_url, key)
        args.out.mkdir(parents=True, exist_ok=True)
        with open_store(args.out / "evaluation.sqlite") as store:
            kind = ImprovementEvaluation if args.evaluate == IMPROVEMENTS else Evaluation
            evaluation = kind(store, case_sets, client, args.model, args.repeat, args.base_url)
            print(f"At most {evaluation.total} runs of a workflow", file=sys.stderr)
            try:
                for done, total, doing in evaluation.run():
                    print(f"\r{done}/{total} {doing} …", end="", file=sys.stderr, flush=True)
            finally:
                print(file=sys.stderr)
                report = evaluation.report()
                text = as_markdown(report, earlier)
                (args.out / "report.md").write_text(text, encoding="utf-8")
                found = json.dumps(report, indent=2, ensure_ascii=False)
                (args.out / "report.json").write_text(found + "\n", encoding="utf-8")
    except KeyboardInterrupt:
        print("Stopped: the same command goes on from here", file=sys.stderr)
        return 1
    except ApplicationError as error:
        _print_error(error.message, error.errors)
        return 1
    print(text)
    return int(report["runs"]["done"] < report["runs"]["expected"])


def _earlier(file: Optional[Path]) -> Any:
    """The report to compare with, read before anything runs."""
    if file is None:
        return None
    try:
        report = json.loads(file.read_text(encoding="utf-8"))
        as_markdown(report, report)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise ApplicationError(f"{file} is no report: {error!r}") from None
    return report


def _print_error(message: str, errors: Any) -> None:
    details: List[str] = [f"  {error}" for error in errors or []]
    print("\n".join([f"error: {message}", *details]), file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
