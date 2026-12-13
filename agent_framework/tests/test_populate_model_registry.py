"""Tests for the populate_model_registry.py command line."""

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
