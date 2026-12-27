"""What several test files of the Studio share: a Studio with something to show, and waiting for it."""

import json
import time
from pathlib import Path
from typing import Any, Dict, Optional

from starlette.testclient import TestClient

from agent_framework.studio import create_app
from agent_framework.tests.test_example_workflows import EXAMPLES_DIR


def _load(name: str) -> Dict[str, Any]:
    with open(EXAMPLES_DIR / f"{name}.json", encoding="utf-8") as f:
        return json.load(f)  # type: ignore[no-any-return]


def _start(client: TestClient, file: str, **body: Any) -> Any:
    return client.post("/api/runs", json={"file": file, **body})


def _finished(client: TestClient, run_id: str, timeout: float = 150) -> Dict[str, Any]:
    """The run once it is no longer queued, running or suspended; every read on the way must succeed.

    A suspended run resumes in its own thread a moment after an escalation is
    resolved, so it is waited for too.
    """
    deadline = time.monotonic() + timeout
    while True:
        response = client.get(f"/api/runs/{run_id}")
        assert response.status_code == 200, response.text
        run: Dict[str, Any] = response.json()
        if run["status"] not in ("queued", "running", "suspended"):
            return run
        assert time.monotonic() < deadline, "the run did not finish"
        time.sleep(0.01)


class _SchemaClient:
    """Answers task nodes with minimal valid outputs, as a real (not dry-run) client."""

    def __init__(self) -> None:
        from agent_framework.dry_run import DryRunClient

        self.chat = DryRunClient().chat


def _inbox_app(run_store_path: Path, **kwargs: Any) -> TestClient:
    return TestClient(
        create_app(
            run_store_path, EXAMPLES_DIR, llm_client=_SchemaClient(), default_model="m", **kwargs
        )
    )


def _start_approval(client: TestClient) -> str:
    workflow = _load("reply_approval")
    response = _start(
        client, "reply_approval.json", input=workflow["workflow_input"]["examples"][0]
    )
    assert response.status_code == 202, response.text
    return str(response.json()["run_id"])


def _wait_for(check: Any, timeout: float = 150) -> Any:
    deadline = time.monotonic() + timeout
    while not (value := check()):
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)
    return value


def _open_escalation(client: TestClient, run_id: str) -> Dict[str, Any]:
    """The open question the run page shows: the run's own or a child run's."""
    return _wait_for(
        lambda: next(
            (
                e
                for e in client.get(f"/api/runs/{run_id}").json()["escalations"]
                if e["status"] == "open"
            ),
            None,
        )
    )


def _say(
    client: TestClient, run_id: str, action: str, answer: Optional[str] = None
) -> Dict[str, Any]:
    """Answer the run's open escalation as the run page does (no claim); returns it as
    the run page saw it."""
    escalation = _open_escalation(client, run_id)
    seen = next(
        e
        for e in client.get(f"/api/runs/{run_id}").json()["escalations"]
        if e["escalation_id"] == escalation["escalation_id"]
    )
    response = client.post(
        f"/api/escalations/{escalation['escalation_id']}/resolve",
        json={
            "responder": "alex",
            "action": action,
            "response": {"answer": answer} if answer is not None else None,
        },
    )
    assert response.status_code == 200, response.text
    _wait_for(
        lambda: (
            client.get(f"/api/escalations/{escalation['escalation_id']}").json()["status"]
            == "resolved"
        )
    )
    return seen


def _built(client: TestClient, run_id: str) -> Dict[str, Any]:
    """The run once it has finished (its build, if any, with it)."""
    return _wait_for(
        lambda: (
            (run := client.get(f"/api/runs/{run_id}").json())["status"]
            not in ("queued", "running", "suspended")
            and run
        ),
        timeout=60,  # a dry build takes some 20 s, more on a busy machine
    )


def _triage_input() -> Dict[str, Any]:
    return _load("support_ticket_triage")["workflow_input"]["examples"][0]  # type: ignore[no-any-return]
