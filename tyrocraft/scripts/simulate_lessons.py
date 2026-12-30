"""How soon harm done by lessons is noticed, and how often there is a false alarm.

    python -m tyrocraft.scripts.simulate_lessons

Simulates a node whose first answers are valid with one probability with lessons and with
another one without, half of the invalid ones failing for good, and applies the ``lessons``
recommendation after each execution, as after each run: with the control group and the test
that the engine uses, with a fixed ``control_share``, and as they were before (10% without
lessons, the last 200 executions, each look tested as if it were the only one). Prints the
table of ``docs/guide/analytics.md``; run it again after a change of the rule or of the share.
"""

import argparse
import os
import random
import sys
from concurrent.futures import ProcessPoolExecutor
from typing import Dict, List, Optional, Sequence, Tuple

from tyrocraft.core.agent_memory import DEFAULT_CONTROL_SHARE, trial_over
from tyrocraft.core.analytics import DEFAULT_CERTAINTY, DEFAULT_DELTA, DEFAULT_MIN_EXECUTIONS
from tyrocraft.core.lessons_effect import TRIAL_SHARE, z_score
from tyrocraft.core.recommendations import lessons_gap, rate_gap

#: First-pass rates without and with lessons
CASES = ((0.8, 0.8), (0.9, 0.9), (0.8, 0.7), (0.9, 0.8), (0.9, 0.7))
#: The control group: None as the engine draws it, else a fixed control_share
RULES: Dict[str, Tuple[bool, Optional[float]]] = {
    "Before": (False, DEFAULT_CONTROL_SHARE),
    "Now": (True, None),
    "Now, `control_share: 0.1`": (True, 0.1),
}
SOON, LATE = 500, 2000
_BEFORE_RANGE = 200


def noticed_after(
    control: float, taught: float, now: bool, share: Optional[float], limit: int, seed: str
) -> Optional[int]:
    """The execution after which switching lessons off is recommended, if by the ``limit``-th."""
    draw = random.Random(seed)
    trial = [0, 0, 0, 0]
    # By share: valid at the first attempt, failed and all, with and without lessons
    counts: Dict[float, List[int]] = {}
    drawn: List[Tuple[float, int, bool, bool]] = []
    for execution in range(1, limit + 1):
        current = share
        if current is None:
            current = DEFAULT_CONTROL_SHARE if trial_over(trial) else TRIAL_SHARE
        side = 3 if draw.random() < current else 0
        chance = draw.random()
        rate = control if side else taught
        passed, failed = chance < rate, chance >= (1 + rate) / 2
        if share is None and current == TRIAL_SHARE:
            trial[side and 2] += passed
            trial[(side and 2) + 1] += 1
        drawn.append((current, side, passed, failed))
        _count(counts, drawn[-1], 1)
        if not now and execution > _BEFORE_RANGE:
            _count(counts, drawn[execution - _BEFORE_RANGE - 1], -1)
        if (_now if now else _before)(list(counts.values())):
            return execution
    return None


def _count(counts: Dict[float, List[int]], drawn: Tuple[float, int, bool, bool], by: int) -> None:
    share, side, passed, failed = drawn
    count = counts.setdefault(share, [0] * 6)
    count[side] += by * passed
    count[side + 1] += by * failed
    count[side + 2] += by


def _now(counts: List[List[int]]) -> bool:
    both = [c for c in counts if c[2] and c[5]]
    strata = {
        metric: [(float(c[i]), float(c[2]), float(c[i + 3]), float(c[5])) for c in both]
        for i, metric in enumerate(("first_pass_rate", "failure_rate"))
    }
    thresholds = (DEFAULT_DELTA, DEFAULT_MIN_EXECUTIONS, DEFAULT_CERTAINTY)
    return lessons_gap(strata, *thresholds) is not None


def _before(counts: List[List[int]]) -> bool:
    [count] = counts
    groups: List[Dict[str, float]] = [
        {"executions": n, "first_pass_rate": passed / n, "failure_rate": failed / n}
        for passed, failed, n in (count[:3], count[3:])
        if n
    ]
    thresholds = (DEFAULT_DELTA, DEFAULT_MIN_EXECUTIONS, z_score(DEFAULT_CERTAINTY))
    return len(groups) == 2 and rate_gap(groups[0], groups[1], *thresholds) is not None


def noticed(rule: str, case: Tuple[float, float], nodes: int, limit: int = LATE) -> List[int]:
    """When it was noticed, for those of ``nodes`` simulated nodes where it was."""
    found = (noticed_after(*case, *RULES[rule], limit, f"{case} {i}") for i in range(nodes))
    return [execution for execution in found if execution is not None]


def _cell(job: Tuple[str, Tuple[float, float], int]) -> str:
    found = noticed(*job)
    soon = sum(execution <= SOON for execution in found)
    return f"{soon / job[2]:.0%} / {len(found) / job[2]:.0%}"


def table(nodes: int) -> str:
    """The table of the documentation."""
    jobs = [(rule, case, nodes) for rule in RULES for case in CASES]
    with ProcessPoolExecutor(os.cpu_count()) as pool:
        cells = list(pool.map(_cell, jobs))
    names = [
        f"False alarm at {a:.0%}" if a == b else f"Drop from {a:.0%} to {b:.0%}" for a, b in CASES
    ]
    lines = ["| | " + " | ".join(names) + " |", "|---" * (len(CASES) + 1) + "|"]
    for i, rule in enumerate(RULES):
        row = cells[i * len(CASES) : (i + 1) * len(CASES)]
        lines.append(f"| {rule} | " + " | ".join(row) + " |")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--nodes", type=int, default=3000, help="simulated per cell (3000)")
    nodes = parser.parse_args(argv).nodes
    if nodes < 1:
        parser.error("--nodes must be at least 1")
    print(f"Noticed within {SOON} / {LATE:,} executions, of {nodes:,} simulated nodes each:\n")
    print(table(nodes))
    return 0


if __name__ == "__main__":
    sys.exit(main())
