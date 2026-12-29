"""Tests for the documentation generator (tyrocraft/scripts/generate_docs.py)."""

import json
from dataclasses import fields
from pathlib import Path

import pytest

from tyrocraft.application.project_settings import StudioSettings
from tyrocraft.interfaces.commands import COMMANDS
from tyrocraft.scripts import generate_docs as gen


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class TestCommittedDocs:
    """The repository's documentation as committed."""

    @pytest.mark.parametrize(
        "path", gen.generated_files(), ids=lambda p: str(p.relative_to(gen.ROOT))
    )
    def test_generated_sections_are_current(self, path: Path) -> None:
        assert gen.render(path) == path.read_text(encoding="utf-8"), (
            "stale generated section: run python -m tyrocraft.scripts.generate_docs"
        )

    @pytest.mark.parametrize("path", gen.doc_files(), ids=lambda p: str(p.relative_to(gen.ROOT)))
    def test_relative_links_resolve(self, path: Path) -> None:
        assert gen.broken_links(path) == []

    def test_studio_page_has_no_long_lines(self) -> None:
        text = (gen.ROOT / "docs/guide/studio.md").read_text(encoding="utf-8")
        long = [line[:80] for line in gen.MARKER.sub("", text).splitlines() if len(line) > 1000]
        assert long == []

    def test_check_passes(self) -> None:
        assert gen.main(["--check"]) == 0


class TestRender:
    def test_replaces_only_the_marked_section(self, tmp_path: Path) -> None:
        doc = write(
            tmp_path / "page.md",
            "# Page\n\nIntro.\n\n<!-- BEGIN GENERATED: toc -->\nold\n<!-- END GENERATED: toc -->\n\n"
            "## First\n\n### Nested `code`\n\n```md\n## Not a heading\n```\n\n## Second\n",
        )
        rendered = gen.render(doc, tmp_path)
        assert (
            "<!-- BEGIN GENERATED: toc -->\n- [First](#first)\n  - [Nested `code`](#nested-code)\n"
            "- [Second](#second)\n<!-- END GENERATED: toc -->" in rendered
        )
        assert rendered.endswith("## Second\n") and "Intro." in rendered

    def test_is_idempotent(self, tmp_path: Path) -> None:
        doc = write(
            tmp_path / "page.md",
            "<!-- BEGIN GENERATED: toc -->\n<!-- END GENERATED: toc -->\n\n## A\n",
        )
        once = gen.render(doc, tmp_path)
        doc.write_text(once, encoding="utf-8")
        assert gen.render(doc, tmp_path) == once

    def test_unknown_section_is_an_error(self, tmp_path: Path) -> None:
        doc = write(
            tmp_path / "page.md", "<!-- BEGIN GENERATED: nope -->\n<!-- END GENERATED: nope -->\n"
        )
        with pytest.raises(ValueError, match="nope"):
            gen.render(doc, tmp_path)


class TestLinks:
    @pytest.mark.parametrize(
        ("heading", "anchor"),
        [
            ("Human-in-the-Loop", "human-in-the-loop"),
            ("SchemaLoader (`schema_loader.py`)", "schemaloader-schema_loaderpy"),
            ("1.2 What the Framework Handles", "12-what-the-framework-handles"),
            ("[Linked](x.md) title", "linked-title"),
        ],
    )
    def test_slug_is_githubs(self, heading: str, anchor: str) -> None:
        assert gen.slug(heading) == anchor

    def test_broken_links_are_found(self, tmp_path: Path) -> None:
        write(tmp_path / "other.md", "# Other\n\n## Part\n")
        doc = write(
            tmp_path / "page.md",
            "# Page\n\n## Here\n\n[ok](other.md#part) [ok](#here) [web](https://x.org/a.md#b) "
            "[file](missing.md) [anchor](other.md#gone) [self](#gone) `[code](skipped.md)`\n\n"
            "```\n[fenced](skipped.md)\n```\n",
        )
        assert gen.broken_links(doc) == ["missing.md", "other.md#gone", "#gone"]

    def test_duplicate_headings_are_numbered(self, tmp_path: Path) -> None:
        doc = write(tmp_path / "page.md", "## Usage\n\n## Usage\n")
        assert gen.anchors(doc) == {"usage", "usage-1"}


class TestIndex:
    def test_lists_each_document_with_its_first_sentence(self, tmp_path: Path) -> None:
        write(tmp_path / "docs/guide/a.md", "# Alpha\n\nAlpha does [this](b.md). More.\n")
        write(tmp_path / "docs/DESIGN.md", "# Design\n\n`code` first: decides.\n")
        readme = write(tmp_path / "README.md", "")
        index = gen.docs_index(readme, tmp_path)
        assert "**Guides**" in index and "**Design**" in index
        assert index.index("**Guides**") < index.index("**Design**")
        assert "| [Alpha](docs/guide/a.md) | Alpha does this. |" in index
        assert "| [Design](docs/DESIGN.md) | `code` first: decides. |" in index

    def test_a_note_at_the_start_is_not_what_a_page_is_about(self, tmp_path: Path) -> None:
        write(
            tmp_path / "docs/guide/a.md", "# Alpha\n\n> **Experimental.** May go.\n\nDoes this.\n"
        )
        index = gen.docs_index(write(tmp_path / "README.md", ""), tmp_path)
        assert "| [Alpha](docs/guide/a.md) | Does this. |" in index

    def test_links_are_relative_to_the_index(self, tmp_path: Path) -> None:
        write(tmp_path / "README.md", "# Root\n\nThe root.\n")
        page = write(tmp_path / "docs/guide/a.md", "")
        assert "| [Root](../../README.md) | The root. |" in gen.docs_index(page, tmp_path)


class TestFromCode:
    def test_cli_commands_cover_every_command(self) -> None:
        table = gen.cli_commands(gen.ROOT / "README.md", gen.ROOT)
        for command in COMMANDS:
            words = " ".join(w for w in ("tyrocraft", command.group, command.action) if w)
            assert f"| `{words}` |" in table
        for top in ("studio", "worker", "mcp", "assets import", "assets export", "store copy"):
            assert f"| `tyrocraft {top}` |" in table

    def test_cli_project_options(self) -> None:
        table = gen.cli_commands(gen.ROOT / "README.md", gen.ROOT)
        assert "| `tyrocraft workflows list` |  | all |" in table
        assert "| all but `--server`, `--json` |" in table  # studio and worker

    def test_mcp_tools_have_their_parameters(self) -> None:
        pytest.importorskip("mcp")
        table = gen.mcp_tools(gen.ROOT / "README.md", gen.ROOT)
        assert (
            "| `execute_workflow(file, workflow_input, dry_run, idempotency_key, claim)` | acts | Start"
            in table
        )
        assert table.count("\n| `") == 26

    def test_studio_settings_list_every_field_with_a_meaning(self) -> None:
        table = gen.studio_settings(gen.ROOT / "README.md", gen.ROOT)
        rows = {r.split("`")[1]: r.split(" | ") for r in table.splitlines()[2:]}
        assert list(rows) == [f.name for f in fields(StudioSettings)]
        assert all(cells[1].strip() for cells in rows.values())
        assert rows["base_url"][-1] == "`--base-url` |"

    def test_schema_enums_follow_enums_json(self) -> None:
        defs = json.loads((gen.PACKAGE / "schemas/common/enums.json").read_text())["$defs"]
        text = gen.schema_enums(gen.ROOT / "README.md", gen.ROOT)
        assert f"**{len(defs['node_type']['enum'])} Node Types**" in text
        assert all(f"`{value}`" in text for value in defs["execution_strategy"]["enum"])

    def test_common_schemas_list_definitions_and_users(self) -> None:
        table = gen.common_schemas(gen.ROOT / "README.md", gen.ROOT)
        row = next(
            r for r in table.splitlines() if r.startswith("| `fields.json` | `identifier` |")
        )
        assert "`task_decomposer_output_schema.json`" in row and "`common/subtask.json`" in row

    def test_package_layout_uses_docstrings(self) -> None:
        layout = gen.package_layout(gen.ROOT / "README.md", gen.ROOT)
        assert "- `core/`: " in layout and "  - `workflow_engine.py`: WorkflowEngine" in layout
        assert "  - `nodes/`: The node types" in layout
        assert "tests" not in layout and ":func:" not in layout
