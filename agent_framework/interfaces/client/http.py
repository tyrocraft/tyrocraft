"""``HttpClient`` and ``AsyncHttpClient``: the
:class:`~agent_framework.interfaces.client.protocol.Client` and
:class:`~agent_framework.interfaces.client.protocol.AsyncClient` protocols over
the Studio REST API, on :mod:`httpx`."""

import json
from typing import Any, Awaitable, Dict, Generic, List, Mapping, Optional, Type, TypeVar, Union
from urllib.parse import quote

import httpx

from agent_framework.application.errors import (
    ApplicationError,
    BadRequest,
    Conflict,
    Forbidden,
    Invalid,
    NotFound,
)
from agent_framework.interfaces.client.protocol import Record

# Error status -> error class, the inverse of ``interfaces.api.base.ERROR_STATUS``. 409 is both
# ``Conflict`` and ``Unavailable`` there; it comes back as ``Conflict``.
ERRORS: Dict[int, Type[ApplicationError]] = {
    400: BadRequest,
    403: Forbidden,
    404: NotFound,
    409: Conflict,
    422: Invalid,
}

Params = Dict[str, Any]
R = TypeVar("R")


def _segment(value: str, path: bool = False) -> str:
    """``value`` quoted for a URL path: one segment, or (``path``) several separated
    by ``/``. Dot segments are escaped so that they reach the server unresolved."""
    parts = value.split("/") if path else [value]
    return "/".join(
        part.replace(".", "%2E") if part in (".", "..") else quote(part, safe="") for part in parts
    )


def _last(last: Optional[int]) -> str:
    """``?last=`` of the analytics windows: a number of runs, or ``all`` for None."""
    return "all" if last is None else str(last)


def _request_args(params: Optional[Params], body: Any, content: Optional[str]) -> Dict[str, Any]:
    """The :meth:`httpx.Client.request` arguments: ``params`` that are None left out,
    ``body`` sent as JSON, ``content`` as JSON text verbatim."""
    if body is not None:
        content = json.dumps(body)
    return {
        "params": {k: v for k, v in (params or {}).items() if v is not None},
        "content": None if content is None else content.encode("utf-8"),
        "headers": {"Content-Type": "application/json"} if content is not None else None,
    }


def _result(response: httpx.Response) -> Record:
    """The JSON response body, or the error it stands for raised."""
    try:
        data = response.json()
    except ValueError:
        data = None
    if response.is_success:
        return data if isinstance(data, dict) else {}
    if not isinstance(data, dict):
        raise ApplicationError(response.text or response.reason_phrase)
    message = str(data.pop("error", response.reason_phrase))
    errors = data.pop("errors", None)
    error = ERRORS.get(response.status_code, ApplicationError)
    raise error(message, errors=errors, details=data or None)


class _HttpOperations(Generic[R]):
    """Every operation as ``self._request(method, path, ...)``."""

    def _request(
        self,
        method: str,
        path: str,
        params: Optional[Params] = None,
        body: Any = None,
        content: Optional[str] = None,
    ) -> R:
        raise NotImplementedError

    # Workflows and schemas

    def list_workflows(self) -> R:
        return self._request("GET", "/api/workflows")

    def get_workflow(self, file: str) -> R:
        return self._request("GET", f"/api/workflows/{_segment(file, path=True)}")

    def validate_workflow(self, document: Any) -> R:
        return self._request("POST", "/api/validate", content=json.dumps(document))

    def save_workflow(self, file: str, document: Union[str, Mapping[str, Any]]) -> R:
        text = document if isinstance(document, str) else json.dumps(document, indent=2)
        return self._request("POST", f"/api/workflows/{_segment(file, path=True)}", content=text)

    def list_schemas(self) -> R:
        return self._request("GET", "/api/schemas")

    def get_schema(self, name: str) -> R:
        return self._request("GET", f"/api/schemas/{_segment(name, path=True)}")

    def asset_history(self, kind: str, path: str) -> R:
        return self._request(
            "GET", f"/api/assets/{_segment(kind)}/history/{_segment(path, path=True)}"
        )

    # Runs and builds

    def list_runs(
        self,
        workflow_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> R:
        params = {"workflow_id": workflow_id, "status": status, "limit": limit}
        return self._request("GET", "/api/runs", params)

    def get_run(self, run_id: str) -> R:
        return self._request("GET", f"/api/runs/{_segment(run_id)}")

    def get_node_run(self, run_id: str, node_run_id: str) -> R:
        return self._request("GET", f"/api/runs/{_segment(run_id)}/nodes/{_segment(node_run_id)}")

    def start_run(
        self, file: str, workflow_input: Optional[Record] = None, dry_run: bool = False
    ) -> R:
        body = {"file": file, "input": workflow_input or {}, "dry_run": dry_run}
        return self._request("POST", "/api/runs", body=body)

    def start_build(self, task: Record, dry_run: bool = False) -> R:
        return self._request("POST", "/api/builds", body={"task": task, "dry_run": dry_run})

    def cancel_run(self, run_id: str, responder: Any) -> R:
        return self._request(
            "POST", f"/api/runs/{_segment(run_id)}/cancel", body={"responder": responder}
        )

    # Event log

    def events(self, after: int = 0, limit: int = 100) -> R:
        return self._request("GET", "/api/event-log", {"after": after, "limit": limit})

    def run_events(self, run_id: str, after: int = 0) -> R:
        return self._request("GET", f"/api/runs/{_segment(run_id)}/event-log", {"after": after})

    # Analytics and recommendations

    def analytics_overview(self) -> R:
        return self._request("GET", "/api/analytics/workflows")

    def workflow_analytics(
        self, workflow_id: str, run_id: Optional[str] = None, last: Optional[int] = None
    ) -> R:
        return self._request(
            "GET",
            f"/api/analytics/workflows/{_segment(workflow_id)}",
            {"run_id": run_id, "last": last},
        )

    def workflow_history(self, workflow_id: str, last: Optional[int] = 200) -> R:
        return self._request(
            "GET",
            f"/api/analytics/workflows/{_segment(workflow_id)}/history",
            {"last": _last(last)},
        )

    def node_analysis(self, workflow_id: str, node_id: str, last: Optional[int] = 200) -> R:
        return self._request(
            "GET",
            f"/api/analytics/workflows/{_segment(workflow_id)}/nodes/{_segment(node_id)}",
            {"last": _last(last)},
        )

    def workflow_recommendations(self, workflow_id: str, last: Optional[int] = 200) -> R:
        return self._request(
            "GET",
            f"/api/analytics/workflows/{_segment(workflow_id)}/recommendations",
            {"last": _last(last)},
        )

    def list_recommendations(self, status: Optional[str] = None) -> R:
        return self._request("GET", "/api/recommendations", {"status": status})

    def acknowledge(self, workflow_id: str, responder: Any) -> R:
        return self._request(
            "POST",
            f"/api/recommendations/{_segment(workflow_id)}/acknowledge",
            body={"responder": responder},
        )

    def dismiss(
        self,
        workflow_id: str,
        recommendation_id: str,
        responder: Any,
        value: Optional[float] = None,
    ) -> R:
        return self._request(
            "POST",
            f"/api/recommendations/{_segment(workflow_id)}/dismiss",
            body={"responder": responder, "id": recommendation_id, "value": value},
        )

    # Escalations

    def list_escalations(
        self,
        status: Optional[List[str]] = None,
        run_id: Optional[str] = None,
        claimed_by: Optional[str] = None,
        unclaimed: bool = False,
        limit: Optional[int] = None,
    ) -> R:
        params = {
            "status": ",".join(status) if status else None,
            "run_id": run_id,
            "claimed_by": claimed_by,
            "unclaimed": "1" if unclaimed else None,
            "limit": limit,
        }
        return self._request("GET", "/api/escalations", params)

    def get_escalation(self, escalation_id: str) -> R:
        return self._request("GET", f"/api/escalations/{_segment(escalation_id)}")

    def act_on_escalation(
        self,
        escalation_id: str,
        verb: str,
        responder: str = "",
        action: str = "",
        response: Any = None,
        idempotency_key: Optional[str] = None,
    ) -> R:
        body = {
            "responder": responder,
            "action": action,
            "response": response,
            "idempotency_key": idempotency_key,
        }
        return self._request(
            "POST", f"/api/escalations/{_segment(escalation_id)}/{_segment(verb)}", body=body
        )

    # Schedules

    def list_schedules(self) -> R:
        return self._request("GET", "/api/schedules")

    def get_schedule(self, schedule_id: str) -> R:
        return self._request("GET", f"/api/schedules/{_segment(schedule_id)}")

    def check_schedule(self, file: str, cron: Any, timezone: Any = None) -> R:
        params = {"file": file, "cron": cron, "timezone": timezone}
        return self._request("GET", "/api/schedules/check", params)

    def create_schedule(self, document: Any) -> R:
        return self._request("POST", "/api/schedules", content=json.dumps(document))

    def update_schedule(self, schedule_id: str, document: Any) -> R:
        return self._request(
            "PUT", f"/api/schedules/{_segment(schedule_id)}", content=json.dumps(document)
        )

    def delete_schedule(self, schedule_id: str) -> R:
        return self._request("DELETE", f"/api/schedules/{_segment(schedule_id)}")

    # Settings and browse

    def get_settings(self) -> R:
        return self._request("GET", "/api/settings")

    def save_settings(self, document: Any) -> R:
        return self._request("PUT", "/api/settings", content=json.dumps(document))

    def browse(self, path: Optional[str] = None, files: bool = False) -> R:
        return self._request("GET", "/api/browse", {"path": path, "files": "1" if files else None})

    # Copy assets and stores

    def copy_assets(
        self,
        direction: Any,
        workflows: Any = None,
        schemas: Any = None,
        prompts: Any = None,
        dry_run: bool = False,
        author: Optional[str] = None,
        kinds: Optional[List[str]] = None,
    ) -> R:
        body = {
            "direction": direction,
            "workflows": workflows,
            "schemas": schemas,
            "prompts": prompts,
            "dry_run": dry_run,
            "author": author,
            "kinds": kinds,
        }
        return self._request("POST", "/api/assets/copy", body=body)

    def copy_store(self, target: Any, dry_run: bool = False) -> R:
        return self._request("POST", "/api/store/copy", body={"target": target, "dry_run": dry_run})


class HttpClient(_HttpOperations[Record]):
    """Every Studio operation, as a request to a running Studio's REST API.

    Args:
        base_url: The Studio's address, e.g. ``http://127.0.0.1:8000``
        http: The :class:`httpx.Client` to send requests with instead (its
            ``base_url`` applies), e.g. Starlette's ``TestClient`` for an
            in-process app; :meth:`close` closes it
        timeout: Seconds to wait for a response, when ``http`` isn't given

    Raises:
        ValueError: Neither or both of ``base_url`` and ``http`` are given
    """

    def __init__(
        self,
        base_url: Optional[str] = None,
        *,
        http: Optional[httpx.Client] = None,
        timeout: float = 30.0,
    ) -> None:
        if (base_url is None) == (http is None):
            raise ValueError("Give either base_url or http")
        self.http = http or httpx.Client(base_url=base_url or "", timeout=timeout)

    def __enter__(self) -> "HttpClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        self.http.close()

    def _request(
        self,
        method: str,
        path: str,
        params: Optional[Params] = None,
        body: Any = None,
        content: Optional[str] = None,
    ) -> Record:
        return _result(self.http.request(method, path, **_request_args(params, body, content)))


class AsyncHttpClient(_HttpOperations[Awaitable[Record]]):
    """Every Studio operation as a coroutine, a request to a running Studio's REST API.

    Args:
        base_url: The Studio's address, e.g. ``http://127.0.0.1:8000``
        http: The :class:`httpx.AsyncClient` to send requests with instead (its
            ``base_url`` applies), e.g. one on :class:`httpx.ASGITransport` for an
            in-process app; :meth:`close` closes it
        timeout: Seconds to wait for a response, when ``http`` isn't given

    Raises:
        ValueError: Neither or both of ``base_url`` and ``http`` are given
    """

    def __init__(
        self,
        base_url: Optional[str] = None,
        *,
        http: Optional[httpx.AsyncClient] = None,
        timeout: float = 30.0,
    ) -> None:
        if (base_url is None) == (http is None):
            raise ValueError("Give either base_url or http")
        self.http = http or httpx.AsyncClient(base_url=base_url or "", timeout=timeout)

    async def __aenter__(self) -> "AsyncHttpClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    async def close(self) -> None:
        await self.http.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        params: Optional[Params] = None,
        body: Any = None,
        content: Optional[str] = None,
    ) -> Record:
        response = await self.http.request(method, path, **_request_args(params, body, content))
        return _result(response)
