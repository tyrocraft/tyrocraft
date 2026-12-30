"""``LocalClient`` and ``AsyncLocalClient`` pass the client contract, and the protocol has
every use case."""

import inspect
import typing
from types import ModuleType
from typing import Iterator, List

import pytest

from tyrocraft.application import (
    AppContext,
    access,
    activity,
    analytics,
    assets,
    bpmn,
    escalations,
    evaluations,
    events,
    groups,
    improvement,
    learning,
    lessons,
    logs,
    runs,
    schedules,
    workflows,
)
from tyrocraft.application import settings as settings_uc
from tyrocraft.interfaces.client import (
    AsyncClient,
    AsyncHttpClient,
    AsyncLocalClient,
    Client,
    HttpClient,
    LocalClient,
)
from tyrocraft.interfaces.client.protocol import Operations
from tyrocraft.tests.client_contract import ClientContract, Project, Synced, synced

# Public helpers of the use case modules that are not operations of their own
HELPERS = {
    "execute_evaluation",  # by the worker
    "acting_in",
    "location",
    "now",
    "digest",
    "session_name",
    "logged_for",
    "count_documents",
    "copy_server",  # copy_store(with_groups=True)
    "project_context",
    "log_in",  # a browser's, over HTTP only
    "log_out_everywhere",
    "whoami",
    "claiming",
    "set_preferences",
    "claims_by_default",
    "local_user",
    "keep_settings",
    "sees_all",
    "renew_local_token",
    "revoke_local_tokens",
    # a request as a whole: start_run, start_draft_run, start_build and resume_run
    "start_definition",  # of a file of this machine: tyrocraft run
    "start_requested",
    "build_requested",
    "resume_requested",
    "once",
    "given_task",
    "latest_event",
    "list_events",
    "run_finished",
    "prune",
    "prune_events",
    "prune_events_due",
    "kpis",
    "responder_name",
    "presentations",
    "launch",
    "count_waiting",
    "execute_job",
    "engine",
    "check_model",
    "checked_workflow",
    "launch_scheduled",
    "ship_schedules",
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
    access,
    activity,
    analytics,
    assets,
    bpmn,
    escalations,
    evaluations,
    events,
    groups,
    improvement,
    learning,
    lessons,
    logs,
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
    for client in (LocalClient, AsyncLocalClient, HttpClient, AsyncHttpClient):
        missing = [name for name in operations if not callable(getattr(client, name, None))]
        assert missing == []
    # the clients declare only how they send a call (#305)
    for protocol in (Client, AsyncClient):
        assert {"send", "close"} == {n for n in vars(protocol) if not n.startswith("_")}


@pytest.mark.parametrize("name", sorted(n for n in vars(Operations) if not n.startswith("_")))
def test_every_client_has_the_declared_signature(name: str) -> None:
    declared = getattr(Operations, name)
    assert typing.get_origin(typing.get_type_hints(declared)["return"]).__name__ == "Call"
    for client in (LocalClient(None), AsyncLocalClient(None)):  # type: ignore[arg-type]
        assert inspect.signature(getattr(client, name)) == inspect.signature(declared)
        assert getattr(client, name).__doc__ == declared.__doc__
