"""Do lessons help? One answer from the executions with lessons and the control group without.

:func:`lessons_effect` compares the first-pass rates of the two groups. Executions are only
compared with those that had equal settings (a :data:`Stratum`); the differences within the
strata are combined, weighted by their size (Mantel-Haenszel), so that a node or model with
better answers and more lessons doesn't look like an effect of the lessons. The share of the
control group is one of these settings: it changes over time, as other things may.

The confidence interval is Newcombe's for the difference of two proportions (his method 10,
from Wilson's intervals), which also works for small groups and rates near 0% or 100%. With
several strata it uses the weighted rates and the effective size of each group.

:func:`repeated_z` is for a test that looks again after every execution.
"""

import math
from statistics import NormalDist
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

#: The answers, and how they are worded
HELP, HARM, NO_DIFFERENCE, NOT_ENOUGH = "help", "harm", "no_difference", "not_enough"
TITLES = {
    HELP: "Lessons help",
    HARM: "Lessons do harm",
    NO_DIFFERENCE: "No clear difference",
    NOT_ENOUGH: "Not enough runs yet",
}
#: Why there is no answer
NO_ANSWER = {
    "no_model": "No execution in these runs asked a model, and only those use lessons.",
    "not_recorded": "These runs don't have the settings of their requests to a model recorded, as "
    "those of earlier versions, so they can't be compared.",
    "memory_off": "Agent memory was off in these runs, so there were no lessons to use.",
    "no_lessons": "No execution in these runs had lessons to compare. Either nothing was learned "
    "yet, or all lessons are pinned (those are never left out), or an earlier version, which "
    "didn't record it, ran them.",
    "no_control_group": "No execution in these runs went without its lessons, so there is nothing "
    "to compare with. Either there were too few so far, or the control group is switched off "
    "(control_share is 0).",
    "only_control_group": "Every execution in these runs went without its lessons, so there is "
    "nothing to compare with.",
    "no_equal_settings": "Executions with and without lessons never had the same model, prompt, "
    "parameters and tools, so they can't be compared.",
}
VALID_NOT_GOOD = (
    "This says how often answers were valid at the first attempt, not whether they were good."
)

_EPSILON = 1e-9
#: Valid and invalid executions that are added to each stratum to estimate its spread, or a few
#: that all passed would seem certain. Towards 50%, so never less spread than there is
_ADDED = 2
#: Steps that the text names at most
_NAMED = 5
#: More executions than this times those there are aren't worth an estimate
_MAX_GROWTH = 2**20

#: A node's first executions with a prompt and output schema, of which :data:`TRIAL_SHARE` run
#: without lessons, to tell soon whether they help
TRIAL_EXECUTIONS = 500
TRIAL_SHARE = 0.5
#: What they tell, as the sum of n * m / (n + m) over the strata
_TRIAL_EVIDENCE = TRIAL_EXECUTIONS * TRIAL_SHARE * (1 - TRIAL_SHARE)

#: Of executions with equal settings: valid at the first attempt and all, with and without lessons
Stratum = Tuple[int, int, int, int]


def z_score(certainty: float) -> float:
    """How many standard errors a two-sided test or interval of this certainty spans."""
    return NormalDist().inv_cdf((1 + certainty) / 2)


def wilson_interval(rate: float, size: float, z: float) -> Tuple[float, float]:
    """Wilson's score interval for a proportion."""
    spread = z * math.sqrt(rate * (1 - rate) / size + z * z / (4 * size * size))
    centre, scale = rate + z * z / (2 * size), 1 + z * z / size
    return max(0.0, (centre - spread) / scale), min(1.0, (centre + spread) / scale)


def newcombe_interval(
    rate: float, size: float, other: float, other_size: float, z: float
) -> Tuple[float, float]:
    """Newcombe's interval (method 10) for ``rate - other``."""
    low, high = wilson_interval(rate, size, z)
    other_low, other_high = wilson_interval(other, other_size, z)
    difference = rate - other
    return (
        difference - math.hypot(rate - low, other_high - other),
        difference + math.hypot(high - rate, other - other_low),
    )


def t_score(certainty: float, freedom: int) -> float:
    """As :func:`z_score`, for a spread estimated from few values (Student's t)."""

    def within(t: float) -> float:
        angle = math.atan(t / math.sqrt(freedom))
        cosine = math.cos(angle)
        odd = freedom % 2
        term, total = (cosine, cosine) if odd else (1.0, 1.0)
        for k in range(2 + odd, freedom - 1, 2):
            term *= cosine * cosine * (k - 1) / k
            total += term
        if odd:
            total = total if freedom > 1 else 0.0
            return 2 / math.pi * (angle + math.sin(angle) * total)
        return math.sin(angle) * total

    low, high = 0.0, 1.0
    while within(high) < certainty:
        high *= 2
    for _ in range(60):
        middle = (low + high) / 2
        low, high = (middle, high) if within(middle) < certainty else (low, middle)
    return high


def paired_interval(differences: Sequence[float], certainty: float) -> Tuple[float, float]:
    """The interval of the mean of at least two differences between -1 and 1, each from a
    case of its own. If all are equal, their spread says nothing: then it leaves room for the
    share of other cases that could have been missed by chance."""
    count, mean = len(differences), sum(differences) / len(differences)
    spread = math.sqrt(sum((d - mean) ** 2 for d in differences) / (count - 1))
    if spread > _EPSILON:
        room = t_score(certainty, count - 1) * spread / math.sqrt(count)
    else:
        room = 1 - (1 - certainty) ** (1 / count)
    return max(-1.0, mean - room), min(1.0, mean + room)


def _combined(
    strata: Sequence[Tuple[float, float, float, float]],
) -> Tuple[float, float, float, float]:
    """The weighted rate and the effective size of the executions with lessons, and of those
    without: of a single stratum its own."""
    weights = [n * m / (n + m) for _, n, _, m in strata]
    shares = [w / sum(weights) for w in weights]
    return (
        *_group(shares, [(passed, n) for passed, n, _, _ in strata]),
        *_group(shares, [(passed, m) for _, _, passed, m in strata]),
    )


def _group(shares: List[float], counts: List[Tuple[float, float]]) -> Tuple[float, float]:
    """The weighted rate of one group over the strata, and how many executions of a single
    stratum would tell it as precisely: differences between the strata are no uncertainty."""
    parts = list(zip(shares, counts, strict=True))
    size = 1 / sum(share * share / n for share, (_, n) in parts)
    # By the counts: rounding could miss 0% and 100%
    if all(passed == 0 for passed, _ in counts):
        return 0.0, size
    if all(passed == n for passed, n in counts):
        return 1.0, size
    rate = min(1.0, sum(share * passed / n for share, (passed, n) in parts))
    variance = 0.0
    for share, (passed, n) in parts:
        own = (passed + _ADDED) / (n + 2 * _ADDED)
        variance += share * share * own * (1 - own) / n
    return rate, max(size, rate * (1 - rate) / variance)


def weighted_rates(strata: Sequence[Tuple[float, float, float, float]]) -> Tuple[float, float]:
    """The rates of the two groups over the strata, weighted by their size."""
    rate, _, other, _ = _combined(strata)
    return rate, other


def repeated_z(strata: Sequence[Tuple[float, float, float, float]]) -> Tuple[float, float]:
    """The difference of the rates (first group minus second), and how many standard errors it
    is from 0, for a test that looks after every execution (both 0 without evidence).

    The standard errors are lowered the more, the further the evidence is from that of
    :data:`TRIAL_EXECUTIONS` (O'Brien and Fleming's bound up to there, its mirror image after).
    So with ``abs(z) > z_score(certainty)``, all looks up to there together give a false alarm in
    either direction with a probability of at most about ``1 - certainty``, and all later ones,
    however many, with no more than that again.
    ``tyrocraft/scripts/simulate_lessons.py`` measures it."""
    evidence = total = variance = 0.0
    for passed, n, other, m in strata:
        if not (n and m):
            continue
        weight, pooled = n * m / (n + m), (passed + other) / (n + m)
        evidence += weight
        total += weight * (passed / n - other / m)
        variance += weight * pooled * (1 - pooled)
    if variance <= _EPSILON:  # all passed, or none
        return 0.0, 0.0
    progress = math.sqrt(evidence / _TRIAL_EVIDENCE)
    return total / evidence, total / math.sqrt(variance) * min(progress, 1 / progress)


def verdict(low: float, high: float, margin: float) -> str:
    """The answer that an interval of the difference gives."""
    if low > _EPSILON:
        return HELP
    if high < -_EPSILON:
        return HARM
    within = low >= -margin - _EPSILON and high <= margin + _EPSILON
    return NO_DIFFERENCE if within else NOT_ENOUGH


def lessons_effect(
    strata: Sequence[Stratum],
    margin: float,
    min_executions: int,
    certainty: float,
    limited: bool = False,
    not_comparable: int = 0,
    steps: Optional[Dict[str, List[str]]] = None,
) -> Dict[str, Any]:
    """The answer from ``strata``, each with executions in both groups (at least one stratum).

    - ``help`` or ``harm``: the interval of the difference excludes 0
    - ``no_difference``: it doesn't, but excludes a difference of more than ``margin``
    - ``not_enough``: neither, or a group has fewer than ``min_executions``; with
      ``more_executions``, roughly how many are missing if the rates stay as they are

    ``limited``: older runs may have been left out, so a longer range can help.
    ``not_comparable``: executions left out, as the other group had none with their settings.
    ``steps``: the nodes whose own answer is ``help`` or ``harm``, if there are several nodes.
    """
    z = z_score(certainty)
    taught, taught_size, control, control_size = _combined(strata)
    with_lessons = sum(n for _, n, _, _ in strata)
    without = sum(m for _, _, _, m in strata)
    smaller = min(with_lessons, without)

    def judged(growth: float) -> str:
        if smaller * growth < min_executions - _EPSILON:
            return NOT_ENOUGH
        grown = [(a * growth, n * growth, b * growth, m * growth) for a, n, b, m in strata]
        return verdict(*newcombe_interval(*_combined(grown), z), margin)

    answer = judged(1)
    more = _missing(judged, with_lessons + without) if answer == NOT_ENOUGH else None
    low, high = newcombe_interval(taught, taught_size, control, control_size, z)
    found = {
        "answer": answer,
        "title": TITLES[answer],
        "reason": None,
        "difference": taught - control,
        "interval": [low, high],
        "certainty": certainty,
        "margin": margin,
        "with_lessons": {"executions": with_lessons, "first_pass_rate": taught},
        "control": {"executions": without, "first_pass_rate": control},
        "more_executions": more,
        "comparisons": len(strata),
        "not_comparable": not_comparable,
        "steps": steps,
    }
    return {
        **found,
        "text": _text(found, limited, min_executions if smaller < min_executions else 0),
    }


def no_answer(reason: str) -> Dict[str, Any]:
    """Why lessons can't be judged (a key of :data:`NO_ANSWER`)."""
    return {"answer": None, "title": "No answer", "reason": reason, "text": NO_ANSWER[reason]}


def _missing(judged: Callable[[float], str], executions: int) -> Optional[int]:
    """How many more executions give another answer than NOT_ENOUGH, at the same rates, to two
    digits (None: far too many)."""
    high = 2.0
    while judged(high) == NOT_ENOUGH:
        high *= 2
        if high > _MAX_GROWTH:
            return None
    low = high / 2
    for _ in range(20):
        middle = (low + high) / 2
        low, high = (middle, high) if judged(middle) == NOT_ENOUGH else (low, middle)
    more = math.ceil((high - 1) * executions - 1e-3)
    unit: int = 10 ** max(0, len(str(more)) - 2)
    return math.ceil(more / unit) * unit


def _points(value: float) -> str:
    """Percentage points with their sign, such as ``+8.3`` (0 has none)."""
    rounded = round(value * 100, 1) + 0.0  # no -0.0
    return f"{rounded:+.1f}" if rounded else "0.0"


def _names(nodes: List[str]) -> str:
    more = len(nodes) - _NAMED
    return ", ".join(nodes[:_NAMED]) + (f" and {more} more" if more > 0 else "")


def _text(found: Dict[str, Any], limited: bool, needed: int) -> str:
    """``needed``: the executions each group needs, if one has fewer."""
    taught, control = found["with_lessons"], found["control"]
    low, high = found["interval"]
    if found["comparisons"] == 1:
        start = (
            f"With lessons, {taught['first_pass_rate']:.1%} of "
            f"{_executions(taught['executions'])} gave a valid answer at the first attempt, "
            f"without them {control['first_pass_rate']:.1%} of "
            f"{_executions(control['executions'])}"
        )
    else:  # weighted rates, which aren't shares of these executions
        start = (
            f"On average over {found['comparisons']} comparisons with equal settings each, "
            f"weighted by their size, {taught['first_pass_rate']:.1%} gave a valid answer at the "
            f"first attempt with lessons (from {_executions(taught['executions'])}), and "
            f"{control['first_pass_rate']:.1%} without them "
            f"(from {_executions(control['executions'])})"
        )
    parts: List[str] = [
        f"{start}: a difference of {_points(found['difference'])} percentage points "
        f"({found['certainty'] * 100:g}% confidence interval {_points(low)} to {_points(high)})."
    ]
    steps = found["steps"] or {}
    if steps.get(HELP):
        parts.append(f"Taken alone, lessons help in: {_names(steps[HELP])}.")
    if steps.get(HARM):
        parts.append(f"Taken alone, lessons do harm in: {_names(steps[HARM])}.")
    if steps.get(HELP) or steps.get(HARM):
        parts.append("Of many steps, some are named by chance.")
    if found["answer"] == NO_DIFFERENCE:
        parts.append(f"More than {found['margin'] * 100:g} points either way is unlikely.")
    if found["answer"] == NOT_ENOUGH:
        more = found["more_executions"]
        if needed:
            parts.append(f"Each group needs at least {_executions(needed)}.")
        if more is None:
            parts.append("With these rates and thresholds, no realistic number would tell.")
        else:
            parts.append(f"It takes roughly {_executions(more, ' more')} to tell.")
        if limited:
            parts.append("A longer range of runs may already have them.")
    if found["not_comparable"]:
        parts.append(
            f"Left out: {_executions(found['not_comparable'])} with settings of their own."
        )
    return " ".join([*parts, VALID_NOT_GOOD])


def _executions(count: int, more: str = "") -> str:
    return f"{count:,}{more} execution{'' if count == 1 else 's'}"
