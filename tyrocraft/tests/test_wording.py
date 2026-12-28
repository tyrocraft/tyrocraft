"""The words for suggestions, as docs/guide/glossary.md defines them (#37)."""

import re
from pathlib import Path

import pytest

from tyrocraft.application.models import MemoryLesson
from tyrocraft.core import NodeMemory
from tyrocraft.core.decisions import decisions, held_back, record_decision

ROOT = Path(__file__).parents[2]
#: Names that the glossary's terms replaced
RETIRED = re.compile(
    r"LessonSuggestion|LessonProposal|RecommendationProposal|suggest_lesson_change"
    r"|review_suggestion|accept_recommendation|suggestion_id|suggestion_waits|suggested_at"
    r"|lessons suggest\b|recommendations accept\b|/suggestions\b|memory\.suggest\b"
    r"|recommendations/\S*/accept\b|acknowledge\|accept\b|\.suggestion\b"
    r"|(?i:suggested (changes? of )?lessons?\b|suggested changes? (of|to) (a )?lessons?\b)"
)
#: The history keeps the old names, and so do stores of old versions
LEFT_OUT = {"CHANGELOG.md", "test_wording.py", "test_learning_store.py", "learning_v1.json"}
#: At the end of a line that has to name them, to read what an old version stored
FORMER = "# former names"


def _files():
    folders = ("docs", "examples", "scripts", "tyrocraft")
    for paths in (ROOT.glob("*.md"), *((ROOT / folder).rglob("*") for folder in folders)):
        for path in paths:
            if path.suffix in {
                ".py",
                ".js",
                ".mjs",
                ".json",
                ".md",
                ".css",
                ".html",
                ".sh",
                ".yml",
                ".toml",
            }:
                if path.name not in LEFT_OUT:
                    yield path


def test_no_retired_name_comes_back():
    files = list(_files())
    assert len(files) > 200
    found = [
        f"{path.relative_to(ROOT)}:{number}: {match.group()}"
        for path in files
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if (match := RETIRED.search(line)) and not line.endswith(FORMER)
    ]
    assert not found, "See docs/guide/glossary.md:\n" + "\n".join(found)


@pytest.mark.parametrize(
    "text",
    [
        "`lessons suggest`",
        "POST /api/lessons/x/suggestions",
        "Suggested changes of lessons",
        "/api/recommendations/{_segment(workflow_id)}/accept",
        "lesson.suggestion",
    ],
)
def test_retired_names_are_recognized(text):
    assert RETIRED.search(text)


@pytest.mark.parametrize("text", ["suggest_changes", "max_suggestions", "suggested_model"])
def test_names_that_fit_the_glossary_stay(text):
    assert not RETIRED.search(text)


def test_a_store_with_the_former_names_still_opens():
    memory = NodeMemory()
    memory.record("wf", "a", "1", ["L"], run_id="r1")
    lesson_id = memory.lessons("wf")[0]["lesson_id"]
    former = {"suggestion_id": "x", "status": "open", "action": "delete", "text": None}
    memory.store.update_one(memory.collection, {"lesson_id": lesson_id}, {"suggestion": former})
    for _ in range(10):
        record_decision(
            memory.store, "suggestion", "delete", "mcp", False, "ben", "wf", "a", lesson_id
        )

    [lesson] = memory.lessons("wf")
    assert MemoryLesson.model_validate(lesson).proposed_change is None
    assert [d.about for d in decisions(memory.store, "wf")] == ["suggestion"] * 10
    assert held_back(memory.store, "wf") == {}
    change = memory.propose_change(lesson_id, "delete", "Useless")["proposed_change"]
    gone = memory.review_change(lesson_id, change["change_id"], True, "ben")
    assert gone["proposed_change"]["status"] == "accepted" and not memory.lessons("wf")
