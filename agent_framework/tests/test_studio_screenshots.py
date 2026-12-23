"""The user guide's screenshots: each one its pages ask for can be taken, and only visible changes are written."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_framework.scripts.studio_screenshots import GUIDE, MARKER, SHOTS, place, take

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


def test_an_unchanged_studio_gives_no_new_images(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from agent_framework.tests.test_studio import _has_playwright

    if not _has_playwright():
        pytest.skip("needs Node.js with Playwright and a Chromium")
    assert take(tmp_path) == list(SHOTS)
    (tmp_path / "inbox.webp").write_bytes((tmp_path / "runs.webp").read_bytes())
    assert take(tmp_path) == ["inbox"]
