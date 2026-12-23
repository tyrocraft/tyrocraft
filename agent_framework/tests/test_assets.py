"""Tests for the asset catalog: store and directory backends, versions, references."""

import json
import threading
from pathlib import Path
from typing import Iterator

import pytest

from agent_framework.core.assets import (
    AssetCatalog,
    AssetError,
    AssetNotFound,
    AssetReferenceError,
    DirectoryAssets,
    StoreAssets,
    bundled_assets,
    check_path,
    content_hash,
    references,
    used_assets,
)
from agent_framework.core.nosql_engine import SQLiteEngine, TinyDBEngine, open_store

EXAMPLES = Path(__file__).resolve().parents[1] / "workflows" / "templates"
SCHEMA = '{"type": "object"}'


@pytest.fixture(params=[TinyDBEngine, SQLiteEngine])
def store(request: pytest.FixtureRequest) -> Iterator[StoreAssets]:
    with request.param(":memory:") as engine:
        yield StoreAssets(engine)


@pytest.fixture
def directory(tmp_path: Path) -> DirectoryAssets:
    return DirectoryAssets(
        {
            "workflow": tmp_path / "workflows",
            "schema": [tmp_path / "schemas", tmp_path / "shared"],
            "prompt": tmp_path / "prompts",
            "mcp": tmp_path,
        }
    )


@pytest.fixture(params=["store", "directory"])
def catalog(request: pytest.FixtureRequest, store: StoreAssets, directory: DirectoryAssets):
    backend = store if request.param == "store" else directory
    return AssetCatalog(backend, [bundled_assets()])


# ----------------------------------------------------------------- paths


@pytest.mark.parametrize(
    "kind,path",
    [
        ("schema", "../x.json"),
        ("schema", "/abs.json"),
        ("schema", "a//b.json"),
        ("schema", "a/./b.json"),
        ("schema", ".hidden/b.json"),
        ("schema", "a\\b.json"),
        ("schema", "a.md"),
        ("prompt", "a/system.json"),
        ("thing", "a.json"),
    ],
)
def test_invalid_paths_are_refused(kind: str, path: str) -> None:
    with pytest.raises(AssetError):
        check_path(kind, path)


def test_valid_paths() -> None:
    assert check_path("schema", "common/fields.json") == "common/fields.json"
    assert check_path("prompt", "a/system.txt") == "a/system.txt"


# ----------------------------------------------------------- store versions


def test_store_keeps_immutable_revisions(store: StoreAssets) -> None:
    first = store.put("schema", "a.json", SCHEMA, author="ana")
    same = store.put("schema", "a.json", SCHEMA, author="bo")
    second = store.put("schema", "a.json", '{"type": "string"}', author="bo")

    assert (first.revision, same.revision, second.revision) == (1, 1, 2)
    assert same == first  # unchanged content: no new revision
    assert first.hash == content_hash(SCHEMA) and first.created_by == "ana"
    assert first.created_at and first.source == "store"
    assert store.get("schema", "a.json") == second
    assert store.get("schema", "a.json", revision=1) == first
    assert store.get("schema", "a.json", revision=3) is None
    assert [a.revision for a in store.history("schema", "a.json")] == [1, 2]
    assert [a.path for a in store.list("schema")] == ["a.json"]  # latest only
    assert store.list("prompt") == [] and store.get("prompt", "a.json") is None


def test_store_content_is_kept_byte_for_byte(store: StoreAssets) -> None:
    content = '{\r\n  "b": 1,\n  "a": "ü"\n}'  # key order, CRLF, non-ASCII
    assert store.put("schema", "a.json", content).content == content


def test_store_revisions_are_unique_across_connections(tmp_path: Path) -> None:
    path = tmp_path / "assets.sqlite"
    with open_store(path) as first, open_store(path) as second:
        stores = [StoreAssets(first), StoreAssets(second)]

        def save(i: int) -> None:
            for n in range(10):
                stores[i % 2].put("schema", "a.json", json.dumps({"n": f"{i}-{n}"}))

        threads = [threading.Thread(target=save, args=(i,)) for i in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        history = stores[0].history("schema", "a.json")
        assert [a.revision for a in history] == list(range(1, 41))
        assert len(first.find("assets", {"latest": True})) == 1


# ---------------------------------------------------------------- directories


def test_directories_are_searched_in_order(directory: DirectoryAssets, tmp_path: Path) -> None:
    (tmp_path / "shared" / "common").mkdir(parents=True)
    (tmp_path / "shared" / "common" / "x.json").write_text("{}")
    (tmp_path / "shared" / "a.json").write_text('{"from": "shared"}')
    saved = directory.put("schema", "a.json", SCHEMA)

    assert saved.source == str((tmp_path / "schemas").resolve()) and saved.revision is None
    assert directory.get("schema", "a.json").content == SCHEMA  # first directory wins
    assert [a.path for a in directory.list("schema")] == ["a.json", "common/x.json"]
    assert directory.history("schema", "a.json") == [directory.get("schema", "a.json")]
    assert directory.get("schema", "a.json", revision=1) is None


def test_directory_put_is_byte_for_byte(directory: DirectoryAssets, tmp_path: Path) -> None:
    directory.put("prompt", "a/system.md", "line\r\nnext\n")
    assert (tmp_path / "prompts" / "a" / "system.md").read_bytes() == b"line\r\nnext\n"
    assert not list((tmp_path / "prompts" / "a").glob(".*"))  # no temporary file left


def test_directory_ignores_hidden_and_escaping_files(tmp_path: Path) -> None:
    root = tmp_path / "schemas"
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "x.json").write_text("{}")
    (tmp_path / "outside.json").write_text("{}")
    (root / "link.json").symlink_to(tmp_path / "outside.json")
    backend = DirectoryAssets({"schema": root})
    assert backend.list("schema") == []
    with pytest.raises(AssetError, match="outside"):
        backend.get("schema", "link.json")


def test_read_only_directories_refuse_saves() -> None:
    with pytest.raises(AssetError):
        bundled_assets().put("schema", "x.json", SCHEMA)
    with pytest.raises(AssetError):
        DirectoryAssets({"schema": "x"}).put("prompt", "a/system.md", "text")


# -------------------------------------------------------------------- catalog


def test_catalog_falls_back_to_bundled_and_shadows(catalog: AssetCatalog) -> None:
    bundled = catalog.get("schema", "common/fields.json")
    assert bundled.source.endswith("schemas")
    mine = catalog.save("schema", "common/fields.json", bundled.content.replace("\n", " "))
    assert catalog.get("schema", "common/fields.json") == mine
    listed = {a.path: a for a in catalog.list("schema")}
    assert listed["common/fields.json"] == mine and "common/workflow.json" in listed
    assert catalog.history("schema", "common/fields.json")[-1] == mine


def test_catalog_get_and_resolve(catalog: AssetCatalog) -> None:
    with pytest.raises(AssetNotFound):
        catalog.get("schema", "nope.json")
    catalog.save("prompt", "mine/system.txt", "Be brief.")
    assert catalog.resolve("prompt", "mine/system").path == "mine/system.txt"
    assert catalog.resolve("prompt", "task_clarifier/system").path == "task_clarifier/system.md"
    assert catalog.resolve("schema", "common/fields").path == "common/fields.json"
    assert catalog.resolve("schema", "../escape") is None


def test_catalog_checks_content(catalog: AssetCatalog) -> None:
    with pytest.raises(AssetError, match="not valid JSON"):
        catalog.save("workflow", "w.json", "{not json")
    with pytest.raises(AssetError, match="must be text"):
        catalog.save("schema", "a.json", {"type": "object"})  # type: ignore[arg-type]
    assert catalog.save("prompt", "a/system.md", "not JSON, fine").content == "not JSON, fine"


# ----------------------------------------------------------------- references


def test_schema_references_resolve_against_the_schema_path() -> None:
    content = json.dumps(
        {
            "a": {"$ref": "fields.json#/$defs/id"},
            "b": {"$ref": "#/$defs/local"},
            "c": [{"$ref": "../top.json"}, {"$ref": "https://example.com/s.json"}],
            "d": {"$ref": "./fields.json"},
        }
    )
    assert references("schema", "common/x.json", content) == [
        ("schema", "common/fields.json"),
        ("schema", "top.json"),
    ]


def test_workflow_references() -> None:
    workflow = {
        "nodes": [
            {
                "input_schema": {"source_type": "file", "file_path": "in.json"},
                "output_schema": {"source_type": "reference", "reference": "common/x#/$defs/y"},
                "system_prompt": {"source_type": "file", "file_path": "task/system.md"},
            },
            {"system_prompt": {"source_type": "file", "file_path": "summary.txt"}},
            {"system_prompt": {"source_type": "component", "component": "task_decomposer"}},
            {"input_schema": {"source_type": "inline", "inline": {}}},
        ]
    }
    assert references("workflow", "w.json", json.dumps(workflow)) == [
        ("schema", "in.json"),
        ("schema", "common/x"),
        ("prompt", "task/system"),
        ("prompt", "summary/system"),  # as the schema resolver reads a bare file name
        ("prompt", "task_decomposer/system"),
    ]
    assert references("prompt", "a/system.md", "{}") == []


def test_saving_with_missing_references_is_refused(catalog: AssetCatalog) -> None:
    workflow = {
        "nodes": [
            {
                "input_schema": {"source_type": "file", "file_path": "ticket.json"},
                "system_prompt": {"source_type": "file", "file_path": "triage/system.md"},
                "output_schema": {"source_type": "reference", "reference": "common/fields"},
            }
        ]
    }
    content = json.dumps(workflow)
    with pytest.raises(AssetReferenceError) as error:
        catalog.save("workflow", "triage.json", content)
    assert error.value.missing == [("schema", "ticket.json"), ("prompt", "triage/system")]
    assert catalog.find("workflow", "triage.json") is None

    catalog.save("schema", "ticket.json", SCHEMA)
    catalog.save("prompt", "triage/system.md", "Triage the ticket.")
    assert catalog.save("workflow", "triage.json", content).path == "triage.json"
    assert catalog.save("schema", "bad.json", '{"$ref": "gone.json"}', check_references=False)


def test_every_bundled_and_example_reference_resolves() -> None:
    catalog = AssetCatalog(DirectoryAssets({"workflow": EXAMPLES}), [bundled_assets()])
    checked = 0
    for kind in ("schema", "workflow"):
        for asset in catalog.list(kind):
            assert catalog.missing_references(kind, asset.path, asset.content) == [], asset.path
            checked += len(references(kind, asset.path, asset.content))
    assert checked > 100


# ------------------------------------------------ loaders and engine (phase 2)


class _Recording:
    """A DryRunClient that records the messages of every call."""

    def __init__(self) -> None:
        from agent_framework.dry_run import DryRunClient

        self._inner = DryRunClient()
        self.calls: list = []
        self.chat = self.completions = self

    def create(self, **kwargs):  # type: ignore[no-untyped-def]
        self.calls.append(kwargs["messages"])
        return self._inner.chat.completions.create(**kwargs)


@pytest.fixture
def project() -> Iterator[AssetCatalog]:
    """A project whose schemas, prompt and workflow are only in the store."""
    with open_store("sqlite:///:memory:") as engine:
        catalog = AssetCatalog(StoreAssets(engine), [bundled_assets()])
        catalog.save("schema", "common/list.json", '{"type": "array", "items": {"type": "string"}}')
        catalog.save(
            "schema",
            "common/summary.json",
            json.dumps(
                {
                    "type": "object",
                    "required": ["headline", "points"],
                    "properties": {"headline": {"type": "string"}, "points": {"$ref": "list.json"}},
                }
            ),
        )
        catalog.save("prompt", "summary/system.md", "STORE PROMPT: summarize the text as JSON.")
        workflow = json.loads((EXAMPLES / "single_task_summary.json").read_text())
        component = workflow["nodes"][0]["agent_component"]
        component["output_schema"] = {"source_type": "file", "file_path": "common/summary.json"}
        component["system_prompt"] = {"source_type": "file", "file_path": "summary/system.md"}
        catalog.save("workflow", "summary.json", json.dumps(workflow))
        yield catalog


def test_loaders_read_the_store(project: AssetCatalog) -> None:
    from agent_framework.core import PromptLoader, SchemaLoader

    schemas = SchemaLoader(assets=project)
    assert schemas.get_resolved_schema("common/summary")["properties"]["points"] == {
        "type": "array",
        "items": {"type": "string"},
    }
    assert schemas.load_schema("common/fields")  # bundled fallback
    assert schemas.schema_directories == [] and schemas.schema_directory is None
    prompts = PromptLoader(assets=project)
    assert prompts.load_prompt("summary").startswith("STORE PROMPT")
    assert prompts.get_available_prompts() == {"summary": ["system"]}
    assert prompts.validate_prompt_library() == (True, [])
    with pytest.raises(FileNotFoundError, match="asset catalog"):
        prompts.load_prompt("nowhere")
    with pytest.raises(ValueError, match="not both"):
        SchemaLoader("dir", assets=project)


def test_a_store_ref_cannot_leave_the_assets(project: AssetCatalog) -> None:
    from agent_framework.core import SchemaLoader, SchemaReferenceError

    project.save("schema", "escape.json", '{"$ref": "../../etc/x.json"}', check_references=False)
    project.save("schema", "abs.json", '{"$ref": "file:///etc/x.json"}', check_references=False)
    loader = SchemaLoader(assets=project)
    for name in ("escape", "abs"):
        with pytest.raises(SchemaReferenceError, match="outside the schema directory"):
            loader.get_resolved_schema(name)


def test_the_engine_runs_a_workflow_from_the_store(project: AssetCatalog) -> None:
    from agent_framework.core import WorkflowEngine

    client = _Recording()
    engine = WorkflowEngine(llm_client=client, default_model="dry-run", assets=project)
    workflow = project.get("workflow", "summary.json").json()

    result = engine.execute(workflow, {"text": "Assets live in the store now."})

    assert result.success, result.error
    output = result.output
    assert isinstance(output["headline"], str) and isinstance(output["points"], list)
    assert "STORE PROMPT" in json.dumps(client.calls[0])
    with pytest.raises(ValueError, match="assets or the loaders and directories"):
        WorkflowEngine(llm_client=client, schema_dirs=["x"], assets=project)


# ------------------------------------------------------- run provenance (phase 3)


def test_used_assets_follow_references_transitively(project: AssetCatalog) -> None:
    workflow = project.get("workflow", "summary.json").json()

    used = used_assets(workflow, project, project)

    assert used[0].kind == "workflow" and used[0].path == workflow["workflow_id"]
    assert [(a.kind, a.path, a.revision) for a in used[1:]] == [
        ("schema", "common/summary.json", 1),
        ("prompt", "summary/system.md", 1),
        ("schema", "common/list.json", 1),
    ]
    assert used_assets(workflow, project, project)[0].hash == used[0].hash  # canonical JSON


def _run_and_get_record(project: AssetCatalog, **logger_options):  # type: ignore[no-untyped-def]
    from agent_framework.core import WorkflowEngine, WorkflowStatusLogger

    status = WorkflowStatusLogger(store=open_store(), **logger_options)
    engine = WorkflowEngine(
        llm_client=_Recording(), default_model="dry-run", assets=project, status_logger=status
    )
    result = engine.execute(project.get("workflow", "summary.json").json(), {"text": "Hi."})
    assert result.success, result.error
    return status, status.store.find_one("workflow_runs", {"run_id": result.metadata["run_id"]})


def test_a_run_records_and_snapshots_the_assets_it_used(project: AssetCatalog) -> None:
    status, run = _run_and_get_record(project)

    recorded = {(a["kind"], a["path"]): a for a in run["assets"]}
    prompt = recorded[("prompt", "summary/system.md")]
    assert prompt["revision"] == 1 and prompt["source"] == "store"
    assert status.snapshot(prompt["hash"]) == "STORE PROMPT: summarize the text as JSON."
    assert json.loads(status.snapshot(run["assets"][0]["hash"]))["nodes"]

    # A second run of the same versions adds no snapshot; a new revision adds one.
    count = len(status.store.find("asset_snapshots", {}))
    status.assets_used("other", [project.get("prompt", "summary/system.md")])
    assert len(status.store.find("asset_snapshots", {})) == count
    project.save("prompt", "summary/system.md", "STORE PROMPT v2")
    status.assets_used("other", [project.get("prompt", "summary/system.md")])
    assert len(status.store.find("asset_snapshots", {})) == count + 1
    assert status.snapshot(prompt["hash"]) == "STORE PROMPT: summarize the text as JSON."


def test_recording_assets_can_be_turned_off(project: AssetCatalog) -> None:
    status, run = _run_and_get_record(project, record_assets=False)

    assert "assets" not in run
    assert status.store.find("asset_snapshots", {}) == []
