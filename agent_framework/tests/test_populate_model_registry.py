"""Tests for the populate_model_registry.py command line."""

import json
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import Mock

import pytest
from openai import OpenAI

from agent_framework.scripts import populate_model_registry as script


@pytest.fixture
def run_main(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Run main() with empty input directories and a stand-in client."""
    (tmp_path / "cards").mkdir()
    (tmp_path / "configs").mkdir()
    calls: Dict[str, Any] = {}

    def fake_client(client_type: str, api_key: Any = None, base_url: Any = None) -> Mock:
        calls["base_url"] = base_url
        return Mock(spec=OpenAI)

    def record(self: script.ModelRegistryPopulator, stats: Dict[str, Any]) -> None:
        calls["llm_parameters"] = self.curator.llm_parameters

    monkeypatch.setattr(script, "create_llm_client", fake_client)
    monkeypatch.setattr(script.ModelRegistryPopulator, "print_summary", record)

    def run(*args: str) -> Dict[str, Any]:
        argv: List[str] = ["populate_model_registry.py", "--dry-run"]
        argv += ["--model-cards-dir", str(tmp_path / "cards")]
        argv += ["--deployment-configs-dir", str(tmp_path / "configs"), *args]
        monkeypatch.setattr("sys.argv", argv)
        with pytest.raises(SystemExit) as exit_info:
            script.main()
        calls["exit_code"] = exit_info.value.code
        return calls

    return run


def test_model_and_base_url_options(run_main: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    calls = run_main("--model", "local-model", "--base-url", "http://localhost:8000/v1")
    assert calls == {
        "base_url": "http://localhost:8000/v1",
        "llm_parameters": {"model": "local-model"},
        "exit_code": 0,
    }


def test_model_defaults_to_openai_model(run_main: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_MODEL", "env-model")
    calls = run_main()
    assert calls["llm_parameters"] == {"model": "env-model"}
    assert calls["base_url"] is None


def test_missing_model_is_an_error(
    run_main: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    calls = run_main()
    assert calls == {"exit_code": 2}
    assert "no model chosen: pass --model or set OPENAI_MODEL" in capsys.readouterr().err


def test_curated_models_are_added_and_a_failed_one_is_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("good", "bad", "no-config"):
        (tmp_path / f"{name}.md").write_text(f"# {name}")
        if name != "no-config":
            config = {"endpoint_url": f"http://{name}/v1", "huggingface_id": f"org/{name}"}
            (tmp_path / f"{name}.json").write_text(json.dumps(config))
    asked: List[Dict[str, Any]] = []

    def curate(self: Any, data: Dict[str, Any]) -> Dict[str, Any]:
        asked.append(data)
        if data["model_id"] == "bad":
            raise ValueError("no answer")
        return {"model_id": "good", "basic_info": {}, "metadata": {"confidence_score": 0.9}}

    monkeypatch.setattr(script.ModelMetadataCurator, "execute", curate)
    monkeypatch.setattr(
        script.ModelMetadataCurator, "get_execution_metadata", lambda self: Mock(attempts=1)
    )
    added: List[Dict[str, Any]] = []
    registry = Mock(add_model=added.append, count_models=lambda: 1)
    populator = script.ModelRegistryPopulator(
        tmp_path, tmp_path, tmp_path / "r.db", llm_client=Mock(spec=OpenAI)
    )
    populator.registry = registry

    stats = populator.populate_registry()
    populator.print_summary(stats)

    assert (stats["total_pairs"], stats["successful"], stats["failed"]) == (2, 1, 1)
    assert stats["models"] == ["good"]
    assert {(a["model_id"], a["raw_model_card"], a["huggingface_id"]) for a in asked} == {
        ("good", "# good", "org/good"),
        ("bad", "# bad", "org/bad"),
    }
    [model] = added
    assert model["deployment_config"]["endpoint_url"] == "http://good/v1"
    assert "Successfully added: 1" in capsys.readouterr().out
