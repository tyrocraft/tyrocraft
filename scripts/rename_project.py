"""Give the project another name, in one step and as often as needed.

python scripts/rename_project.py new-name [--module new_name] [--title "New Name"]
python scripts/rename_project.py new-name --dry-run     # count, change nothing

Works on the files that git tracks, which have to be committed. It renames the distribution, the
command, the module and its directory, the environment variables and the title in the texts;
then it updates uv.lock and the generated documentation. Afterwards run scripts/ci_local.sh and
scripts/check_package.sh.

Names in people's data stay as they are, so that nobody has to move anything (KEEP): the home
project's folder, the MCP server's name in saved workflows and mcp.json, and the address of the
repository on GitHub, which is renamed in its settings (GitHub redirects the old one).
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]

#: What has the old name on purpose, whatever the project is called
KEEP = (
    r"\.agent-framework\b",  # ~/.agent-framework, the home project
    r"github\.com/[\w-]+/agent-framework\b",
    r"repos/[\w-]+/agent-framework\b",
    # The framework's own MCP server, as saved workflows and settings name it
    r"(?<=\"server\": \")agent-framework(?=\")",
    r"(?<=\")agent-framework(?=\": \{)",
    r"(?<=OWN_MCP_SERVER = \")agent-framework(?=\")",
    r"(?<=server `)agent-framework(?=`)",
    r"(?<=server ``)agent-framework(?=``)",
    r"(?<=switch off `)agent-framework(?=`)",
    r"\bagent-framework/[a-z_]+",
)

#: Where the old name stays: this script, what is history, and what is generated
SKIP = {"scripts/rename_project.py", "agent_framework/tests/test_rename_project.py", "uv.lock"}


def names(project: str, module: Optional[str], title: Optional[str]) -> Dict[str, str]:
    """Each form of the old name with the new one."""
    if not re.fullmatch(r"[a-z][a-z0-9]*(-[a-z0-9]+)*", project):
        raise ValueError("a name is lower case, with single hyphens: my-project")
    module = module or project.replace("-", "_")
    if not re.fullmatch(r"[a-z][a-z0-9_]*", module):
        raise ValueError("a module's name is lower case, with underscores: my_project")
    title = title or project.replace("-", " ").title()
    return {
        "agent-framework": project,
        "agent_framework": module,
        "AGENT_FRAMEWORK": module.upper(),
        "Agent Framework": title,
    }


def renamed(text: str, new: Dict[str, str]) -> str:
    """``text`` with every form of the old name replaced, except in what :data:`KEEP` matches."""
    kept = "|".join(f"(?:{pattern})" for pattern in KEEP)
    forms = "|".join(map(re.escape, new))
    # "Microsoft Agent Framework" is somebody else's
    pattern = re.compile(rf"(?P<keep>{kept}|Microsoft(?:'s)? Agent Framework)|(?P<form>{forms})")
    return pattern.sub(lambda m: m.group("keep") or new[m.group("form")], text)


def changes(root: Path, files: List[str], new: Dict[str, str]) -> List[Tuple[str, str, str]]:
    """``(old path, new path, new text)`` of every file that changes; binary files keep theirs."""
    found = []
    for file in files:
        if file in SKIP or not (root / file).is_file():
            continue
        path = renamed(file, new)
        try:
            text = (root / file).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = None
        after = renamed(text, new) if text is not None else ""
        if path != file or (text is not None and after != text):
            found.append((file, path, after if text is not None else ""))
    return found


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("name", help="The distribution and the command, e.g. my-project")
    parser.add_argument("--module", help="The module to import (default: the name, with _)")
    parser.add_argument("--title", help="The name in texts (default: the name, capitalised)")
    parser.add_argument("--dry-run", action="store_true", help="Count, but change nothing")
    args = parser.parse_args()
    try:
        new = names(args.name, args.module, args.title)
    except ValueError as error:
        parser.error(str(error))
    if not args.dry_run and _git("status", "--porcelain"):
        parser.error("commit your changes first: this one is easier to undo alone")

    found = changes(ROOT, _git("ls-files").splitlines(), new)
    moved = sum(old != path for old, path, _ in found)
    print(f"{len(found)} files, {moved} of them moved: {new}")
    if args.dry_run:
        return
    for old, path, text in found:
        if text:
            with open(ROOT / old, "w", encoding="utf-8", newline="") as file:
                file.write(text)
        if old != path:
            (ROOT / path).parent.mkdir(parents=True, exist_ok=True)
            _git("mv", old, path)
    # This script and its test work on the old name: they stay, and move with the package
    module = new["agent_framework"]
    _git("mv", "agent_framework/tests/test_rename_project.py", f"{module}/tests/")
    subprocess.run(["uv", "lock", "-q"], cwd=ROOT, check=True)
    subprocess.run(["uv", "sync", "-q", "--extra", "dev"], cwd=ROOT, check=True)
    python = str(ROOT / ".venv/bin/python")
    subprocess.run([python, "-m", f"{module}.scripts.generate_docs"], cwd=ROOT, check=True)
    subprocess.run([python, "-m", "ruff", "check", "-q", "--fix", module], cwd=ROOT, check=True)
    subprocess.run([python, "-m", "ruff", "format", "-q", module, "examples"], cwd=ROOT, check=True)
    print("Done. Now run scripts/ci_local.sh and scripts/check_package.sh, then commit.")


if __name__ == "__main__":
    sys.exit(main())
