"""``LocalClient`` passes the client contract, and the protocol has every use case."""

import inspect
from types import ModuleType
from typing import Iterator, List

import pytest

from agent_framework.application import (
    AppContext,
    analytics,
    assets,
    escalations,
    runs,
    schedules,
    workflows,
)
from agent_framework.application import settings as settings_uc
from agent_framework.interfaces.client import Client, LocalClient
from agent_framework.tests.client_contract import ClientContract, Project

# Public helpers of the use case modules that are not operations of their own
HELPERS = {
    "kpis",
    "responder_name",
    "presentations",
    "assumed_models",
    "launch",
    "execute_job",
    "engine",
    "checked_workflow",
    "launch_scheduled",
    "run_active",
    "check_editable",
    "check_save_target",
    "scan_workflows",
    "classify",
    "load_workflows",
    "workflow_files",
    "by_id_and_version",
    "unchecked_references",
    "schema_references",
    "diagram",
    "graph",
    "validator",
    "describe",
    "prompt_templates",
    "example_input",
}
MODULES: List[ModuleType] = [
    analytics,
    assets,
    escalations,
    runs,
    schedules,
    settings_uc,
    workflows,
]


class TestLocalClient(ClientContract):
    @pytest.fixture
    def client(self, project: Project) -> Iterator[Client]:
        with LocalClient(AppContext.from_settings(**project.options)) as client:
            yield client


def test_every_use_case_is_on_the_protocol() -> None:
    use_cases = {
        name
        for module in MODULES
        for name, function in inspect.getmembers(module, inspect.isfunction)
        if function.__module__ == module.__name__ and not name.startswith("_")
    } - HELPERS
    operations = {name for name in vars(Client) if not name.startswith("_")} - {"close"}
    assert use_cases == operations
    missing = [name for name in operations if not callable(getattr(LocalClient, name, None))]
    assert missing == []
