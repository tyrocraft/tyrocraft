"""``LocalClient`` and ``AsyncLocalClient`` pass the client contract, and the protocol has
every use case."""

import inspect
import typing
from types import ModuleType
from typing import Iterator, List

import pytest

from agent_framework.application import (
    AppContext,
    analytics,
    assets,
    escalations,
    events,
    runs,
    schedules,
    workflows,
)
from agent_framework.application import settings as settings_uc
from agent_framework.interfaces.client import AsyncClient, AsyncLocalClient, Client, LocalClient
from agent_framework.interfaces.client.protocol import AsyncOperations, Operations
from agent_framework.tests.client_contract import ClientContract, Project, Synced, synced

# Public helpers of the use case modules that are not operations of their own
HELPERS = {
    "latest_event",
    "list_events",
    "run_finished",
    "prune_events",
    "prune_events_due",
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
    events,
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


class TestAsyncLocalClient(ClientContract):
    @pytest.fixture
    def client(self, project: Project) -> Iterator[Client]:
        with synced(lambda: AsyncLocalClient(AppContext.from_settings(**project.options))) as c:
            yield c

    def test_is_an_async_client(self, client: Synced) -> None:
        assert isinstance(client.wrapped, AsyncClient)


def test_every_use_case_is_on_the_protocol() -> None:
    use_cases = {
        name
        for module in MODULES
        for name, function in inspect.getmembers(module, inspect.isfunction)
        if function.__module__ == module.__name__ and not name.startswith("_")
    } - HELPERS
    operations = {name for name in vars(Operations) if not name.startswith("_")}
    assert use_cases == operations
    for client in (LocalClient, AsyncLocalClient):
        missing = [name for name in operations if not callable(getattr(client, name, None))]
        assert missing == []
    assert {"close"} == {name for name in vars(Client) if not name.startswith("_")}
    async_operations = {name for name in vars(AsyncOperations) if not name.startswith("_")}
    assert async_operations == operations
    assert {"close"} == {name for name in vars(AsyncClient) if not name.startswith("_")}


@pytest.mark.parametrize("name", sorted(n for n in vars(Operations) if not n.startswith("_")))
def test_the_async_protocol_declares_the_same_operations(name: str) -> None:
    sync, coroutine = getattr(Operations, name), getattr(AsyncOperations, name)
    assert inspect.iscoroutinefunction(coroutine)
    assert inspect.signature(coroutine) == inspect.signature(sync)
    assert typing.get_type_hints(coroutine) == typing.get_type_hints(sync)
