"""The user guide's screenshots: each one its pages ask for can be taken, and only visible changes are written."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from agent_framework.scripts.studio_screenshots import GUIDE, MARKER, SHOTS, place, take
from agent_framework.tests.helpers import needs_browser

COMMENT = "<!-- screenshot: inbox | The Inbox -->\n"


def test_the_guide_asks_for_every_screenshot_once() -> None:
    texts = [page.read_text(encoding="utf-8") for page in GUIDE.glob("*.md")]
    asked = [match["name"] for text in texts for match in MARKER.finditer(text)]
    assert sorted(asked) == sorted(SHOTS)
    # A comment the pattern doesn't match would silently stay without its image
    assert len(asked) == sum(text.count("<!-- screenshot") for text in texts)


def test_place_links_a_screenshot_once_it_exists(tmp_path: Path) -> None:
    images = tmp_path / "images"
    text = f"Before\n\n{COMMENT}\nAfter\n"
    assert place(text, images) == text
    images.mkdir()
    (images / "inbox.webp").touch()
    placed = place(text, images)
    assert placed == f"Before\n\n{COMMENT}![The Inbox](images/inbox.webp)\n\nAfter\n"
    assert place(placed, images) == placed
    renamed = placed.replace("| The Inbox -->", "| Open requests -->")
    assert "![Open requests](images/inbox.webp)\n\nAfter" in place(renamed, images)


def test_place_refuses_an_unknown_screenshot(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="nope"):
        place("<!-- screenshot: nope | Nothing -->\n", tmp_path)


@needs_browser
def test_an_unchanged_studio_gives_no_new_images(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    assert take(tmp_path) == list(SHOTS)
    (tmp_path / "inbox.webp").write_bytes((tmp_path / "runs.webp").read_bytes())
    assert take(tmp_path) == ["inbox"]


def test_the_demo_starts_outside_the_tests_too(tmp_path: Path) -> None:
    """In the tests every client counts as this machine (conftest.py); the script has to say so."""
    pytest.importorskip("fastapi")
    code = (
        "import sys, pathlib\n"
        "from agent_framework.scripts.studio_screenshots import _demo_studio\n"
        "with _demo_studio(pathlib.Path(sys.argv[1])) as (url, ids): print(len(ids))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)], capture_output=True, text=True, timeout=90
    )
    assert done.returncode == 0, done.stderr
