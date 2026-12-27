"""Regenerate the generated sections of the documentation and the bundled prompts.

A generated section sits between ``<!-- BEGIN GENERATED: name -->`` and
``<!-- END GENERATED: name -->``; everything between the two markers is
replaced by :data:`GENERATORS` ``[name]``. The code (or a file's own headings) is
the single source of truth for these sections: edit the code, not the section.

    python -m agent_framework.scripts.generate_docs          # rewrite stale sections
    python -m agent_framework.scripts.generate_docs --check  # exit 1 if any is stale

Both also check every relative link of the documentation: its file, and its
heading anchor in a Markdown file, must exist (exit 1 otherwise).

Generators:

- ``toc``: the file's own ``##`` and ``###`` headings.
- ``docs-index``: every documentation file with its title and first sentence.
- ``cli-options``, ``cli-commands``: the ``agent-framework`` parser (:func:`agent_framework.cli.build_parser`).
- ``studio-settings``: the fields of
  :class:`agent_framework.application.project_settings.StudioSettings`, from their metadata.
- ``mcp-tools``: the tools of :func:`agent_framework.mcp_server.build_server`.
- ``basic-tools``: the tools of :func:`agent_framework.basic_tools_server.build_server`.
- ``schema-enums``: execution strategies and node types of ``schemas/common/enums.json``.
- ``common-schemas``: the definitions of ``schemas/common/*.json``, their descriptions and
  the schemas whose ``$ref`` use them.
- ``control-flow-clarify``, ``control-flow-plan``, ``control-flow-nodes``: the control flow the
  workflow builder can build (:data:`agent_framework.core.control_flow.CONTROL_FLOW_TYPES`), for
  the prompts of the task clarifier and the task decomposer and for the guide.
- ``package-layout``: the package's modules by the first line of their docstrings.
"""

import argparse
import ast
import asyncio
import json
import re
import sys
from dataclasses import fields
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

from agent_framework.core.control_flow import CONTROL_FLOW_TYPES

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "agent_framework"
#: The documentation: README, docs/ and the package's docs (not tests or fixtures).
DOC_GLOBS = (
    "README.md",
    "docs/**/*.md",
    "examples/README.md",
    "agent_framework/docs/*.md",
    "agent_framework/studio/static/guide/*.md",
    "agent_framework/schemas/**/README.md",
)
#: Prompts sent to models: they can have generated sections too, but are no documentation.
PROMPT_GLOB = "agent_framework/prompts/**/*.md"

MARKER = re.compile(
    r"(<!-- BEGIN GENERATED: (?P<name>[\w-]+) -->\n)(?P<body>.*?)(<!-- END GENERATED: (?P=name) -->)",
    re.S,
)
FENCE = re.compile(r"^(```|~~~).*?^\1", re.S | re.M)


def doc_files(root: Path = ROOT) -> List[Path]:
    """The documentation files, sorted (README first)."""
    found = {p for pattern in DOC_GLOBS for p in root.glob(pattern)}
    return sorted(found, key=lambda p: (p.name != "README.md" or p.parent != root, str(p)))


def generated_files(root: Path = ROOT) -> List[Path]:
    """The files that can have generated sections: the documentation and the prompts."""
    return [*doc_files(root), *sorted(root.glob(PROMPT_GLOB))]


def slug(heading: str) -> str:
    """GitHub's anchor for a heading."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading).strip().lower()
    return re.sub(r"[^\w\- ]", "", text).replace(" ", "-")


def headings(text: str, levels: Tuple[int, ...] = (2, 3)) -> Iterator[Tuple[int, str]]:
    """``(level, title)`` of the Markdown headings outside code blocks and generated sections."""
    text = MARKER.sub("", FENCE.sub("", text))
    for match in re.finditer(r"^(#{1,6}) (.+?)\s*$", text, re.M):
        if len(match.group(1)) in levels:
            yield len(match.group(1)), match.group(2)


def toc(path: Path, root: Path) -> str:
    lines = []
    for level, title in headings(path.read_text(encoding="utf-8")):
        lines.append(f"{'  ' * (level - 2)}- [{title}](#{slug(title)})")
    return "\n".join(lines)


def summary(text: str) -> Tuple[str, str]:
    """A document's title (its ``#`` heading) and the first sentence of its first paragraph."""
    text = MARKER.sub("", FENCE.sub("", text))
    title = next((t for _, t in headings(text, (1,))), "")
    paragraphs = re.split(r"\n\s*\n", text.split(f"# {title}", 1)[-1])
    first = next(
        (" ".join(p.split()) for p in paragraphs if p.strip() and p.lstrip()[0] not in "#|-<!"),
        "",
    )
    first = re.sub(r"\[([^]]*)\]\([^)]*\)", r"\1", first)  # links are relative to the document
    sentence = re.match(r"(.+?[.!?])(\s|$)", first)
    return title, sentence.group(1) if sentence else first.rstrip(":")


#: Index sections, in order: a document is in the first whose files or folders hold it (else "Other").
INDEX_GROUPS = (
    ("Studio user guide", ("agent_framework/studio/static/guide",)),
    ("Guides", ("docs/guide",)),
    ("Reference", ("agent_framework/docs", "agent_framework/schemas/common", "examples")),
    ("Project", ("docs/DEVELOPMENT.md", "docs/ROADMAP.md")),
    ("Design", ("docs", "docs/adr")),
)


def docs_index(path: Path, root: Path) -> str:
    groups: Dict[str, List[str]] = {label: [] for label, _ in INDEX_GROUPS}
    up = Path(*([".."] * len(path.parent.relative_to(root).parts)))
    for doc in doc_files(root):
        if doc == path:
            continue
        rel = doc.relative_to(root)
        keys = (rel.as_posix(), rel.parent.as_posix())
        label = next((lb for lb, where in INDEX_GROUPS if set(keys) & set(where)), "Other")
        title, about = summary(doc.read_text(encoding="utf-8"))
        link = (up / doc.relative_to(root)).as_posix()
        groups.setdefault(label, []).append(f"| [{title or doc.stem}]({link}) | {_cell(about)} |")
    sections = []
    for label, rows in groups.items():
        if rows:
            sections.append(
                "\n".join([f"**{label}**", "", "| Document | About |", "|---|---|", *rows])
            )
    return "\n\n".join(sections)


def _cli_common() -> argparse.ArgumentParser:
    """The project options most commands share, documented once (``cli-options``)."""
    from agent_framework import cli

    common = argparse.ArgumentParser(add_help=False)
    cli._add_studio_options(common)
    cli._add_server_option(common)
    common.add_argument("--json", action="store_true", help="Print the API's JSON body")
    return common


def _option(action: argparse.Action) -> str:
    if not action.option_strings:
        name = action.metavar or action.dest
        return f"[{name}]" if action.nargs == "?" else str(name)
    option = action.option_strings[-1]
    if action.nargs == 0:
        return option
    if action.choices and not action.metavar:
        return f"{option} {{{','.join(map(str, action.choices))}}}"
    return f"{option} {action.metavar or action.dest.upper()}"


def _subparsers(parser: argparse.ArgumentParser) -> Dict[str, Tuple[str, argparse.ArgumentParser]]:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            helps = {a.dest: a.help or "" for a in action._choices_actions}
            return {name: (helps.get(name, ""), sub) for name, sub in action.choices.items()}
    return {}


def _cell(text: Optional[str]) -> str:
    return " ".join((text or "").split()).replace("|", "\\|")


def cli_options(path: Path, root: Path) -> str:
    rows = ["| Option | Does |", "|---|---|"]
    for action in _cli_common()._actions:
        rows.append(f"| `{_option(action)}` | {_cell(action.help)} |")
    return "\n".join(rows)


def cli_commands(path: Path, root: Path) -> str:
    from agent_framework.cli import build_parser

    common = [a.option_strings[-1] for a in _cli_common()._actions]
    shared = set(common) | {"-h", "--help"}
    rows = ["| Command | Arguments | Project options | Does |", "|---|---|---|---|"]

    def walk(parser: argparse.ArgumentParser, words: List[str], help_text: str) -> None:
        children = _subparsers(parser)
        if not children:
            options = {o for a in parser._actions for o in a.option_strings}
            own = [a for a in parser._actions if not set(a.option_strings) & shared]
            args = " ".join(f"`{_option(a)}`" for a in own)
            missing = [o for o in common if o not in options]
            taken = [o for o in common if o in options]
            if not missing:
                project = "all"
            elif len(missing) <= len(taken):
                project = "all but " + ", ".join(f"`{o}`" for o in missing)
            else:
                project = ", ".join(f"`{o}`" for o in taken) or "none"
            rows.append(f"| `{' '.join(words)}` | {args} | {project} | {_cell(help_text)} |")
        for name, (child_help, child) in children.items():
            walk(child, [*words, name], child_help)

    walk(build_parser(), ["agent-framework"], "")
    return "\n".join(rows)


def studio_settings(path: Path, root: Path) -> str:
    """Each project setting with its meaning, default and command-line flag."""
    from agent_framework.application.project_settings import StudioSettings

    flags = {a.dest: f"`{a.option_strings[-1]}`" for a in _cli_common()._actions}
    rows = ["| Setting | Meaning | Default | Flag |", "|---|---|---|---|"]
    for f in fields(StudioSettings):
        default = f.metadata.get("default_text")
        if default is None:
            if f.default_factory is list:
                default = "none"
            else:
                default = "not set" if f.default is None else f"`{f.default}`"
        flag = f.metadata.get("flag") or flags.get(f.name, "none")
        rows.append(f"| `{f.name}` | {_cell(f.metadata.get('help'))} | {default} | {flag} |")
    return "\n".join(rows)


def mcp_tools(path: Path, root: Path) -> str:
    from agent_framework.mcp_server import build_server

    # Only the tools' signatures are read
    return _tool_table(build_server(None))  # type: ignore[arg-type]


def basic_tools(path: Path, root: Path) -> str:
    from agent_framework.basic_tools_server import build_server

    return _tool_table(build_server())


def _tool_table(server: Any) -> str:
    """An MCP server's tools with their parameters and the first paragraph of their docstring."""
    tools = asyncio.run(server.list_tools())
    rows = ["| Tool | Kind | Does |", "|---|---|---|"]
    for tool in tools:
        hints = tool.annotations
        kind = "reads" if hints.read_only_hint else "acts" if hints.destructive_hint else "adds"
        params = ", ".join(tool.input_schema.get("properties", {}))
        first = re.split(r"\n\s*\n", tool.description or "")[0].replace("``", "`")
        rows.append(f"| `{tool.name}({params})` | {kind} | {_cell(first)} |")
    return "\n".join(rows)


def _docstring_summary(path: Path) -> str:
    """The first line of a module's docstring."""
    doc = ast.get_docstring(ast.parse(path.read_text(encoding="utf-8"))) or ""
    first = doc.strip().split("\n")[0].replace("``", "`")
    return re.sub(r":\w+:`", "`", first)  # Sphinx roles such as :func:`name`


def package_layout(path: Path, root: Path) -> str:
    """The package's subpackages and modules, and the modules of ``core``, by docstring."""
    lines = []
    for item in sorted(PACKAGE.iterdir()):
        if item.name.startswith(("_", ".")) or item.name == "tests":
            continue
        if (item / "__init__.py").exists():
            lines.append(f"- `{item.name}/`: {_docstring_summary(item / '__init__.py')}")
            if item.name == "core":
                for module in sorted(item.iterdir()):
                    if (module / "__init__.py").exists():
                        summary = _docstring_summary(module / "__init__.py")
                        lines.append(f"  - `{module.name}/`: {summary}")
                    elif module.suffix == ".py" and not module.name.startswith("_"):
                        lines.append(f"  - `{module.name}`: {_docstring_summary(module)}")
        elif item.suffix == ".py":
            lines.append(f"- `{item.name}`: {_docstring_summary(item)}")
    return "\n".join(lines)


def _refs(node: object) -> Iterator[str]:
    """Every ``$ref`` value in a JSON document."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str):
                yield value
            else:
                yield from _refs(value)
    elif isinstance(node, list):
        for value in node:
            yield from _refs(value)


def common_schemas(path: Path, root: Path) -> str:
    """Each common schema file's definitions, their descriptions and the schemas using them."""
    schemas = PACKAGE / "schemas"
    used_by: Dict[Tuple[str, str], set] = {}
    for user in schemas.rglob("*.json"):
        for ref in _refs(json.loads(user.read_text(encoding="utf-8"))):
            file, _, pointer = ref.partition("#/$defs/")
            target = (user.parent / file).resolve() if file else user.resolve()
            name = pointer.split("/")[0]
            if name and target.parent == (schemas / "common").resolve():
                used_by.setdefault((target.name, name), set()).add(
                    user.relative_to(schemas).as_posix()
                )
    rows = ["| File | Definition | Description | Used by |", "|---|---|---|---|"]
    for schema in sorted((schemas / "common").glob("*.json")):
        defs = json.loads(schema.read_text(encoding="utf-8")).get("$defs", {})
        for name, definition in defs.items():
            about = definition.get("description") or (
                f"See `{definition['$ref']}`" if "$ref" in definition else ""
            )
            users = ", ".join(f"`{u}`" for u in sorted(used_by.get((schema.name, name), ())))
            rows.append(f"| `{schema.name}` | `{name}` | {_cell(about)} | {users} |")
    return "\n".join(rows)


def schema_enums(path: Path, root: Path) -> str:
    defs = json.loads((PACKAGE / "schemas/common/enums.json").read_text(encoding="utf-8"))["$defs"]
    lines = []
    for key, label in (("execution_strategy", "Execution Strategies"), ("node_type", "Node Types")):
        values = defs[key]["enum"]
        lines.append(f"- **{len(values)} {label}**: " + ", ".join(f"`{v}`" for v in values))
    return "\n".join(lines)


def control_flow_clarify(path: Path, root: Path) -> str:
    return "\n".join(f"- {t.says}: {t.clarify}" for t in CONTROL_FLOW_TYPES.values() if t.clarify)


def control_flow_plan(path: Path, root: Path) -> str:
    return "\n".join(f"- **{name}** ({t.says}): {t.plan}" for name, t in CONTROL_FLOW_TYPES.items())


def control_flow_nodes(path: Path, root: Path) -> str:
    reference = "../../agent_framework/docs/workflow_definition_schema.md"
    rows = ["| The task says | Node | Notes |", "|---|---|---|"]
    for t in CONTROL_FLOW_TYPES.values():
        node = f"[`{t.node_type}`]({reference}#{t.node_type}-node)"
        rows.append(f"| {t.says} | {node} | {t.notes} |")
    return "\n".join(rows)


GENERATORS: Dict[str, Callable[[Path, Path], str]] = {
    "toc": toc,
    "docs-index": docs_index,
    "cli-options": cli_options,
    "cli-commands": cli_commands,
    "studio-settings": studio_settings,
    "mcp-tools": mcp_tools,
    "basic-tools": basic_tools,
    "schema-enums": schema_enums,
    "package-layout": package_layout,
    "common-schemas": common_schemas,
    "control-flow-clarify": control_flow_clarify,
    "control-flow-plan": control_flow_plan,
    "control-flow-nodes": control_flow_nodes,
}


def render(path: Path, root: Path = ROOT) -> str:
    """``path``'s text with every generated section regenerated."""
    text = path.read_text(encoding="utf-8")

    def replace(match: "re.Match[str]") -> str:
        name = match.group("name")
        if name not in GENERATORS:
            raise ValueError(f"{path}: unknown generated section {name!r}")
        return f"{match.group(1)}{GENERATORS[name](path, root).rstrip()}\n{match.group(4)}"

    return MARKER.sub(replace, text)


LINK = re.compile(r"\]\(([^)\s]+)\)")


def anchors(path: Path) -> set:
    """The heading anchors of a Markdown file (as GitHub makes them, duplicates numbered)."""
    seen: Dict[str, int] = {}
    found = set()
    for _, title in headings(path.read_text(encoding="utf-8"), (1, 2, 3, 4, 5, 6)):
        base = slug(title)
        found.add(f"{base}-{seen[base]}" if base in seen else base)
        seen[base] = seen.get(base, 0) + 1
    return found


def broken_links(path: Path, text: Optional[str] = None) -> List[str]:
    """Relative links of a Markdown file whose file or heading anchor doesn't exist."""
    text = FENCE.sub("", path.read_text(encoding="utf-8") if text is None else text)
    broken = []
    for target in LINK.findall(re.sub(r"`[^`\n]*`", "", text)):
        if re.match(r"[a-z]+:", target):
            continue
        file, _, anchor = target.partition("#")
        dest = (path.parent / file).resolve() if file else path
        if not dest.exists():
            broken.append(target)
        elif anchor and dest.suffix == ".md" and anchor not in anchors(dest):
            broken.append(target)
    return broken


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true", help="Exit 1 if a section is stale")
    args = parser.parse_args(argv)
    stale = []
    for path in generated_files():
        text = path.read_text(encoding="utf-8")
        new = render(path)
        if new != text:
            stale.append(path.relative_to(ROOT))
            if not args.check:
                path.write_text(new, encoding="utf-8")
    for path in stale:
        print(f"{'stale' if args.check else 'updated'}: {path}")
    if args.check and stale:
        print("Run python -m agent_framework.scripts.generate_docs", file=sys.stderr)
    broken = [(p, link) for p in doc_files() for link in broken_links(p)]
    for path, link in broken:
        print(f"broken link: {path.relative_to(ROOT)}: {link}", file=sys.stderr)
    return int(bool(broken) or (args.check and bool(stale)))


if __name__ == "__main__":
    sys.exit(main())
