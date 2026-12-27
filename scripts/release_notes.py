"""Print the changelog's section of a release; fail unless everything agrees on its version.

python scripts/release_notes.py v0.2.0
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def notes(tag: str, version: str, changelog: str) -> str:
    """The section of version ``tag`` names, which has to be ``version``."""
    if tag != f"v{version}":
        raise ValueError(f"the tag is {tag}, but the version is {version}: expected v{version}")
    section = re.search(
        rf"^## {re.escape(version)}\b[^\n]*\n(.*?)(?=^## |\Z)", changelog, re.M | re.S
    )
    if section is None or not section.group(1).strip():
        raise ValueError(f"CHANGELOG.md has no section '## {version}'")
    return section.group(1).strip()


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    from agent_framework import __version__

    try:
        print(notes(sys.argv[1], __version__, (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")))
    except ValueError as error:
        sys.exit(f"error: {error}")
