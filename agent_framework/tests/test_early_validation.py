"""What validation says before a run: fields, schemas, and all errors at once (#621, #593, #322, #648)."""

import copy
import json
import re
import shutil
from pathlib import Path
from typing import Any, Dict, Iterator, List

import pytest

pytest.importorskip("fastapi")

from starlette.testclient import TestClient  # noqa: E402

from agent_framework.core import WorkflowEngine, WorkflowValidator  # noqa: E402
from agent_framework.core.mapping_fields import field_problems, source_schemas  # noqa: E402
from agent_framework.core.schema_loader import SchemaLoader  # noqa: E402
from agent_framework.core.schema_resolver import SchemaResolver  # noqa: E402
from agent_framework.dry_run import DryRunClient  # noqa: E402
from agent_framework.studio import create_app  # noqa: E402
from agent_framework.tests.test_example_workflows import EXAMPLES_DIR  # noqa: E402

PACKAGE = Path(__file__).parents[1]
SIMPLE = "simple_sequential_workflow.json"


def _load(file: str) -> Dict[str, Any]:
    return dict(json.loads((EXAMPLES_DIR / file).read_text()))


def _object(closed: bool = False, **properties: Any) -> Dict[str, Any]:
    schema: Dict[str, Any] = {"type": "object", "properties": properties}
    return {**schema, "additionalProperties": False} if closed else schema


def _problems(schema: Dict[str, Any], path: str, **mapping: Any) -> Any:
    """What reading ``path`` of a node ``a`` with this output schema gives: errors, warnings."""
    entry = {"from": f"a.output.{path}", **mapping}
    node = {"node_id": "b", "node_type": "function", "input_mapping": {"x": entry}}
    return field_problems({"nodes": [node]}, {"a": schema})


TEXT = {"type": "string"}


@pytest.mark.parametrize(
    "schema, path, errors, warnings",
    [
        (_object(headline=TEXT), "headline", 0, 0),
        (_object(headline=TEXT), "headlin", 0, 1),
        (_object(closed=True, headline=TEXT), "headlin", 1, 0),
        ({"type": "object"}, "anything", 0, 0),
        (_object(a=_object(closed=True, b=TEXT)), "a.c", 1, 0),
        (
            _object(items={"type": "array", "items": _object(closed=True, n=TEXT)}),
            "items[0].m",
            1,
            0,
        ),
        (
            _object(items={"type": "array", "items": _object(closed=True, n=TEXT)}),
            "items.*.n",
            0,
            0,
        ),
        (
            _object(items={"type": "array", "items": _object(closed=True, n=TEXT)}),
            "items[*].m",
            1,
            0,
        ),
        ({**_object(a=TEXT), "additionalProperties": _object(closed=True, b=TEXT)}, "z.b", 0, 0),
        ({**_object(a=TEXT), "additionalProperties": _object(closed=True, b=TEXT)}, "z.c", 1, 0),
        ({"anyOf": [_object(closed=True, a=TEXT), _object(closed=True, b=TEXT)]}, "b", 0, 0),
        # What is declared beside the options
        ({**_object(kind=TEXT, text=TEXT), "oneOf": [_object(kind=TEXT)]}, "text", 0, 0),
        ({**_object(closed=True, kind=TEXT), "oneOf": [_object(a=TEXT)]}, "b", 1, 0),
        # An anchor isn't looked up
        (_object(closed=True, o={"$ref": "#o"}), "o.x", 0, 0),
        (_object(closed=True, o={"$ref": "#"}), "o.x", 1, 0),
        ({"anyOf": [_object(closed=True, a=TEXT), {"type": "null"}]}, "b", 1, 0),
        ({"allOf": [_object(closed=True, a=TEXT)]}, "b", 0, 0),
        ({**_object(a={"$ref": "#/$defs/A"}), "$defs": {"A": _object(True, b=TEXT)}}, "a.c", 1, 0),
        ({**_object(a=TEXT), "patternProperties": {"^x": TEXT}}, "xy", 0, 0),
        (_object(a=TEXT), "a.length", 0, 0),
    ],
)
def test_a_field_is_looked_up_in_the_schema(
    schema: Dict[str, Any], path: str, errors: int, warnings: int
) -> None:
    found = _problems(schema, path)
    assert (len(found[0]), len(found[1])) == (errors, warnings), found


def test_a_misspelled_field_names_the_closest_one() -> None:
    [[error], _] = _problems(_object(closed=True, headline=TEXT, body=TEXT), "headlin")
    assert "node 'a' has no field 'headlin' (did you mean 'headline'?)" in error


def test_what_may_be_missing_and_templates() -> None:
    schema = _object(closed=True, headline=TEXT)
    assert _problems(schema, "nope", optional=True) == ([], [])
    assert _problems(schema, "nope", default="") == ([], [])
    entry = {"value": {"text": "See ${a.output.nope} and ${a.output.headline}"}}
    node = {"node_id": "b", "input_mapping": {"x": entry}}
    assert len(field_problems({"nodes": [node]}, {"a": schema})[0]) == 1


@pytest.mark.parametrize(
    "file",
    sorted(
        str(p.relative_to(PACKAGE))
        for p in (PACKAGE / "workflows").rglob("*.json")
        if "nodes" in json.loads(p.read_text())
    ),
)
def test_no_bundled_workflow_gets_a_false_error(file: str) -> None:
    definition = json.loads((PACKAGE / file).read_text())
    schemas, problems = source_schemas(definition, SchemaResolver(SchemaLoader()))
    assert problems == [] and "workflow_input" in schemas
    assert field_problems(definition, schemas)[0] == []


def test_a_wrong_field_stops_a_run_before_its_first_node() -> None:
    definition = _load(SIMPLE)
    first, second = definition["nodes"][:2]
    given = definition["workflow_input"]["examples"][0]
    engine = WorkflowEngine(DryRunClient())
    assert engine.preflight(definition, given) == []

    output = first["agent_component"]["output_schema"]["inline"]
    output["additionalProperties"] = False
    second["input_mapping"]["wrong"] = {"from": f"{first['node_id']}.output.nope"}
    [error] = engine.preflight(definition, given)
    assert "has no field 'nope'" in error


def test_schema_and_reference_errors_come_together() -> None:
    definition = _load(SIMPLE)
    definition["nodes"][1]["dependencies"] = ["nope"]
    references = WorkflowValidator().validate(definition)[1]
    definition["nodes"][0]["node_type"] = "wrong"
    validator = WorkflowValidator()
    valid, errors = validator.validate(definition)
    assert not valid and any("node_type" in e for e in errors)
    assert any("'nope'" in e for e in errors) and len(errors) > len(references) - 1
    assert validator.skipped_checks(definition)
    assert validator.skipped_checks(_load(SIMPLE)) == []


def _broken(definition: Dict[str, Any]) -> Iterator[Any]:
    """The definition with one value after the other replaced by something of the wrong type."""

    def paths(value: Any, path: List[Any]) -> Iterator[List[Any]]:
        if path:
            yield path
        items = (
            value.items()
            if isinstance(value, dict)
            else enumerate(value)
            if isinstance(value, list)
            else ()
        )
        for key, part in items:
            yield from paths(part, [*path, key])

    for path in paths(definition, []):
        for wrong in (None, 7, "x", [], [None], {}):
            changed = copy.deepcopy(definition)
            target: Any = changed
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = wrong
            yield changed


def test_no_malformed_definition_raises() -> None:
    validator = WorkflowValidator()
    for wrong in (None, [], "x", {"nodes": None}, {"nodes": [1]}, {"nodes": [{"node_id": 1}]}):
        assert validator.validate(wrong)[0] is False  # type: ignore[arg-type]
    small = _load("expense_approval.json")
    small["nodes"] = small["nodes"][:3]
    for definition in _broken(small):
        validator.validate(definition)


# ------------------------------------------------------------ over the API


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    (tmp_path / "w").mkdir()
    shutil.copy(EXAMPLES_DIR / "single_task_summary.json", tmp_path / "w" / "ok.json")
    for name in ("workflow_input", "workflow_output"):
        definition = _load("single_task_summary.json")
        definition["workflow_id"] = name
        definition[name] = {"schema": {"source_type": "file", "file_path": "gone.json"}}
        (tmp_path / "w" / f"{name}.json").write_text(json.dumps(definition))
    app = create_app(tmp_path / "s.json", tmp_path / "w", schedule_interval_seconds=None)
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


@pytest.mark.parametrize("name", ["workflow_input", "workflow_output"])
def test_a_missing_schema_file_is_explained(client: TestClient, name: str) -> None:
    detail = client.get(f"/api/workflows/{name}.json")
    assert detail.status_code == 200, detail.text
    [warning] = [w for w in detail.json()["run"]["warnings"] if "gone.json" in w]
    assert warning.startswith(f"The schema of {name} can't be used")
    assert detail.json()["input_schema" if name == "workflow_input" else "output_schema"] is None

    definition = detail.json()["definition"]
    validated = client.post("/api/validate", json=definition)
    assert validated.status_code == 200
    assert any("gone.json" in w for w in validated.json()["run"]["warnings"])

    started = client.post("/api/runs", json={"file": f"{name}.json", "input": {}, "dry_run": True})
    assert started.status_code == 422 and "gone.json" in started.text


def test_wrong_requests_are_answered_with_a_reason(client: TestClient) -> None:
    schedule = client.post("/api/schedules", json={"workflow_file": "ok.json"})
    assert schedule.status_code == 422 and "cron is required" in schedule.json()["error"]
    for path in ("x" * 300, "~nobody-has-this-name", "a\x00b"):
        assert client.get("/api/browse", params={"path": path}).status_code == 404


def test_impossible_paths_are_no_crash(tmp_path: Path) -> None:
    app = create_app(tmp_path / "s.json", settings_path=tmp_path / "studio.json")
    with TestClient(app, raise_server_exceptions=False) as client:
        settings = client.get("/api/settings").json()["settings"]
        for wrong in ("x" * 5000, "a\x00b"):
            assert client.post("/api/store/copy", json={"target": wrong}).status_code == 422
            for field in ("store", "workflows", "mcp", "model_registry"):
                answer = client.put("/api/settings", json={**settings, field: wrong})
                assert answer.status_code == 422, (field, answer.text)
            answer = client.put("/api/settings", json={**settings, "schemas": [wrong]})
            assert answer.status_code == 422


def test_every_reference_of_the_api_description_resolves(client: TestClient) -> None:
    description = client.get("/openapi.json").json()
    text = json.dumps(description)
    names = set(re.findall(r'"#/components/schemas/([^"]+)"', text))
    assert "PromptNode" in names
    assert names <= set(description["components"]["schemas"])
    assert '"$defs"' not in text
