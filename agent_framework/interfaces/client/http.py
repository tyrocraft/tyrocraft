"""``HttpClient`` and ``AsyncHttpClient``: the
:class:`~agent_framework.interfaces.client.protocol.Client` and
:class:`~agent_framework.interfaces.client.protocol.AsyncClient` protocols over
the Studio REST API, on :mod:`httpx`."""

import json
from dataclasses import dataclass
from typing import (
    Any,
    Callable,
    Concatenate,
    Coroutine,
    Dict,
    Generic,
    List,
    Mapping,
    Optional,
    ParamSpec,
    Type,
    TypeVar,
    Union,
)
from urllib.parse import quote

import httpx
from pydantic import BaseModel

from agent_framework.application import models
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
M = TypeVar("M", bound=BaseModel)
P = ParamSpec("P")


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


@dataclass(frozen=True)
class Call(Generic[M]):
    """One operation's request: ``params`` that are None are left out, ``body`` is
    sent as JSON, ``content`` as JSON text verbatim; the response is a ``model``."""

    model: Type[M]
    method: str
    path: str
    params: Optional[Params] = None
    body: Any = None
    content: Optional[str] = None

    def arguments(self) -> Dict[str, Any]:
        """The :meth:`httpx.Client.request` arguments after method and path."""
        content = json.dumps(self.body) if self.body is not None else self.content
        return {
            "params": {k: v for k, v in (self.params or {}).items() if v is not None},
            "content": None if content is None else content.encode("utf-8"),
            "headers": {"Content-Type": "application/json"} if content is not None else None,
        }

    def result(self, response: httpx.Response) -> M:
        """The response body as a ``model``, or the error it stands for raised."""
        try:
            data = response.json()
        except ValueError:
            data = None
        if response.is_success:
            return self.model.model_validate(data if isinstance(data, dict) else {})
        if not isinstance(data, dict):
            raise ApplicationError(response.text or response.reason_phrase)
        message = str(data.pop("error", response.reason_phrase))
        errors = data.pop("errors", None)
        error = ERRORS.get(response.status_code, ApplicationError)
        raise error(message, errors=errors, details=data or None)


class _Requests:
    """Every operation as the request that performs it."""

    # Workflows and schemas

    @staticmethod
    def list_workflows() -> Call[models.WorkflowList]:
        return Call(models.WorkflowList, "GET", "/api/workflows")

    @staticmethod
    def get_workflow(file: str) -> Call[models.WorkflowDetail]:
        return Call(models.WorkflowDetail, "GET", f"/api/workflows/{_segment(file, path=True)}")

    @staticmethod
    def validate_workflow(document: Any) -> Call[models.WorkflowDescription]:
        return Call(
            models.WorkflowDescription, "POST", "/api/validate", content=json.dumps(document)
        )

    @staticmethod
    def save_workflow(
        file: str, document: Union[str, Mapping[str, Any]]
    ) -> Call[models.SavedWorkflow]:
        text = document if isinstance(document, str) else json.dumps(document, indent=2)
        return Call(
            models.SavedWorkflow,
            "POST",
            f"/api/workflows/{_segment(file, path=True)}",
            content=text,
        )

    @staticmethod
    def list_schemas() -> Call[models.SchemaList]:
        return Call(models.SchemaList, "GET", "/api/schemas")

    @staticmethod
    def get_schema(name: str) -> Call[models.SchemaDetail]:
        return Call(models.SchemaDetail, "GET", f"/api/schemas/{_segment(name, path=True)}")

    @staticmethod
    def asset_history(kind: str, path: str) -> Call[models.AssetHistory]:
        return Call(
            models.AssetHistory,
            "GET",
            f"/api/assets/{_segment(kind)}/history/{_segment(path, path=True)}",
        )

    # Runs and builds

    @staticmethod
    def list_runs(
        workflow_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> Call[models.RunList]:
        params = {"workflow_id": workflow_id, "status": status, "limit": limit}
        return Call(models.RunList, "GET", "/api/runs", params)

    @staticmethod
    def get_run(run_id: str) -> Call[models.Run]:
        return Call(models.Run, "GET", f"/api/runs/{_segment(run_id)}")

    @staticmethod
    def get_node_run(run_id: str, node_run_id: str) -> Call[models.NodeRun]:
        return Call(
            models.NodeRun, "GET", f"/api/runs/{_segment(run_id)}/nodes/{_segment(node_run_id)}"
        )

    @staticmethod
    def start_run(
        file: str, workflow_input: Optional[Record] = None, dry_run: bool = False
    ) -> Call[models.RunAccepted]:
        body = {"file": file, "input": workflow_input or {}, "dry_run": dry_run}
        return Call(models.RunAccepted, "POST", "/api/runs", body=body)

    @staticmethod
    def start_build(task: Record, dry_run: bool = False) -> Call[models.RunAccepted]:
        return Call(
            models.RunAccepted, "POST", "/api/builds", body={"task": task, "dry_run": dry_run}
        )

    @staticmethod
    def cancel_run(run_id: str, responder: Any) -> Call[models.RunCancelled]:
        return Call(
            models.RunCancelled,
            "POST",
            f"/api/runs/{_segment(run_id)}/cancel",
            body={"responder": responder},
        )

    # Event log

    @staticmethod
    def events(after: int = 0, limit: int = 100) -> Call[models.EventPage]:
        return Call(models.EventPage, "GET", "/api/event-log", {"after": after, "limit": limit})

    @staticmethod
    def run_events(run_id: str, after: int = 0) -> Call[models.RunEventPage]:
        return Call(
            models.RunEventPage, "GET", f"/api/runs/{_segment(run_id)}/event-log", {"after": after}
        )

    # Analytics and recommendations

    @staticmethod
    def analytics_overview() -> Call[models.AnalyticsOverview]:
        return Call(models.AnalyticsOverview, "GET", "/api/analytics/workflows")

    @staticmethod
    def workflow_analytics(
        workflow_id: str, run_id: Optional[str] = None, last: Optional[int] = None
    ) -> Call[models.WorkflowAnalytics]:
        return Call(
            models.WorkflowAnalytics,
            "GET",
            f"/api/analytics/workflows/{_segment(workflow_id)}",
            {"run_id": run_id, "last": last},
        )

    @staticmethod
    def workflow_history(
        workflow_id: str, last: Optional[int] = 200
    ) -> Call[models.WorkflowHistory]:
        return Call(
            models.WorkflowHistory,
            "GET",
            f"/api/analytics/workflows/{_segment(workflow_id)}/history",
            {"last": _last(last)},
        )

    @staticmethod
    def node_analysis(
        workflow_id: str, node_id: str, last: Optional[int] = 200
    ) -> Call[models.NodeAnalysis]:
        return Call(
            models.NodeAnalysis,
            "GET",
            f"/api/analytics/workflows/{_segment(workflow_id)}/nodes/{_segment(node_id)}",
            {"last": _last(last)},
        )

    @staticmethod
    def workflow_recommendations(
        workflow_id: str, last: Optional[int] = 200
    ) -> Call[models.WorkflowRecommendations]:
        return Call(
            models.WorkflowRecommendations,
            "GET",
            f"/api/analytics/workflows/{_segment(workflow_id)}/recommendations",
            {"last": _last(last)},
        )

    @staticmethod
    def list_recommendations(status: Optional[str] = None) -> Call[models.RecommendationList]:
        return Call(models.RecommendationList, "GET", "/api/recommendations", {"status": status})

    @staticmethod
    def acknowledge(workflow_id: str, responder: Any) -> Call[models.RecommendationItem]:
        return Call(
            models.RecommendationItem,
            "POST",
            f"/api/recommendations/{_segment(workflow_id)}/acknowledge",
            body={"responder": responder},
        )

    @staticmethod
    def dismiss(
        workflow_id: str,
        recommendation_id: str,
        responder: Any,
        value: Optional[float] = None,
    ) -> Call[models.RecommendationItem]:
        return Call(
            models.RecommendationItem,
            "POST",
            f"/api/recommendations/{_segment(workflow_id)}/dismiss",
            body={"responder": responder, "id": recommendation_id, "value": value},
        )

    # Escalations

    @staticmethod
    def list_escalations(
        status: Optional[List[str]] = None,
        run_id: Optional[str] = None,
        claimed_by: Optional[str] = None,
        unclaimed: bool = False,
        limit: Optional[int] = None,
    ) -> Call[models.EscalationList]:
        params = {
            "status": ",".join(status) if status else None,
            "run_id": run_id,
            "claimed_by": claimed_by,
            "unclaimed": "1" if unclaimed else None,
            "limit": limit,
        }
        return Call(models.EscalationList, "GET", "/api/escalations", params)

    @staticmethod
    def get_escalation(escalation_id: str) -> Call[models.EscalationDetail]:
        return Call(models.EscalationDetail, "GET", f"/api/escalations/{_segment(escalation_id)}")

    @staticmethod
    def act_on_escalation(
        escalation_id: str,
        verb: str,
        responder: str = "",
        action: str = "",
        response: Any = None,
        idempotency_key: Optional[str] = None,
    ) -> Call[models.Escalation]:
        body = {
            "responder": responder,
            "action": action,
            "response": response,
            "idempotency_key": idempotency_key,
        }
        return Call(
            models.Escalation,
            "POST",
            f"/api/escalations/{_segment(escalation_id)}/{_segment(verb)}",
            body=body,
        )

    # Schedules

    @staticmethod
    def list_schedules() -> Call[models.ScheduleList]:
        return Call(models.ScheduleList, "GET", "/api/schedules")

    @staticmethod
    def get_schedule(schedule_id: str) -> Call[models.Schedule]:
        return Call(models.Schedule, "GET", f"/api/schedules/{_segment(schedule_id)}")

    @staticmethod
    def check_schedule(file: str, cron: Any, timezone: Any = None) -> Call[models.ScheduleCheck]:
        params = {"file": file, "cron": cron, "timezone": timezone}
        return Call(models.ScheduleCheck, "GET", "/api/schedules/check", params)

    @staticmethod
    def create_schedule(document: Any) -> Call[models.SavedSchedule]:
        return Call(models.SavedSchedule, "POST", "/api/schedules", content=json.dumps(document))

    @staticmethod
    def update_schedule(schedule_id: str, document: Any) -> Call[models.SavedSchedule]:
        return Call(
            models.SavedSchedule,
            "PUT",
            f"/api/schedules/{_segment(schedule_id)}",
            content=json.dumps(document),
        )

    @staticmethod
    def delete_schedule(schedule_id: str) -> Call[models.Deleted]:
        return Call(models.Deleted, "DELETE", f"/api/schedules/{_segment(schedule_id)}")

    # Settings and browse

    @staticmethod
    def get_settings() -> Call[models.SettingsView]:
        return Call(models.SettingsView, "GET", "/api/settings")

    @staticmethod
    def save_settings(document: Any) -> Call[models.SettingsView]:
        return Call(models.SettingsView, "PUT", "/api/settings", content=json.dumps(document))

    @staticmethod
    def browse(path: Optional[str] = None, files: bool = False) -> Call[models.Browse]:
        return Call(
            models.Browse, "GET", "/api/browse", {"path": path, "files": "1" if files else None}
        )

    # Copy assets and stores

    @staticmethod
    def copy_assets(
        direction: Any,
        workflows: Any = None,
        schemas: Any = None,
        prompts: Any = None,
        dry_run: bool = False,
        author: Optional[str] = None,
        kinds: Optional[List[str]] = None,
    ) -> Call[models.AssetsCopied]:
        body = {
            "direction": direction,
            "workflows": workflows,
            "schemas": schemas,
            "prompts": prompts,
            "dry_run": dry_run,
            "author": author,
            "kinds": kinds,
        }
        return Call(models.AssetsCopied, "POST", "/api/assets/copy", body=body)

    @staticmethod
    def copy_store(target: Any, dry_run: bool = False) -> Call[models.StoreCopied]:
        return Call(
            models.StoreCopied,
            "POST",
            "/api/store/copy",
            body={"target": target, "dry_run": dry_run},
        )


def _sent(
    request: Callable[P, Call[M]],
) -> Callable[Concatenate["HttpClient", P], M]:
    """The operation that sends ``request``'s call with an :class:`HttpClient`."""

    def operation(self: "HttpClient", *args: P.args, **kwargs: P.kwargs) -> M:
        return self.send(request(*args, **kwargs))

    operation.__name__ = operation.__qualname__ = request.__name__
    return operation


def _sent_async(
    request: Callable[P, Call[M]],
) -> Callable[Concatenate["AsyncHttpClient", P], Coroutine[Any, Any, M]]:
    """The operation that sends ``request``'s call with an :class:`AsyncHttpClient`."""

    async def operation(self: "AsyncHttpClient", *args: P.args, **kwargs: P.kwargs) -> M:
        return await self.send(request(*args, **kwargs))

    operation.__name__ = operation.__qualname__ = request.__name__
    return operation


class HttpClient:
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

    def send(self, call: "Call[M]") -> M:
        """The result of ``call``: its response parsed into its model."""
        return call.result(self.http.request(call.method, call.path, **call.arguments()))

    list_workflows = _sent(_Requests.list_workflows)
    get_workflow = _sent(_Requests.get_workflow)
    validate_workflow = _sent(_Requests.validate_workflow)
    save_workflow = _sent(_Requests.save_workflow)
    list_schemas = _sent(_Requests.list_schemas)
    get_schema = _sent(_Requests.get_schema)
    asset_history = _sent(_Requests.asset_history)
    list_runs = _sent(_Requests.list_runs)
    get_run = _sent(_Requests.get_run)
    get_node_run = _sent(_Requests.get_node_run)
    start_run = _sent(_Requests.start_run)
    start_build = _sent(_Requests.start_build)
    cancel_run = _sent(_Requests.cancel_run)
    events = _sent(_Requests.events)
    run_events = _sent(_Requests.run_events)
    analytics_overview = _sent(_Requests.analytics_overview)
    workflow_analytics = _sent(_Requests.workflow_analytics)
    workflow_history = _sent(_Requests.workflow_history)
    node_analysis = _sent(_Requests.node_analysis)
    workflow_recommendations = _sent(_Requests.workflow_recommendations)
    list_recommendations = _sent(_Requests.list_recommendations)
    acknowledge = _sent(_Requests.acknowledge)
    dismiss = _sent(_Requests.dismiss)
    list_escalations = _sent(_Requests.list_escalations)
    get_escalation = _sent(_Requests.get_escalation)
    act_on_escalation = _sent(_Requests.act_on_escalation)
    list_schedules = _sent(_Requests.list_schedules)
    get_schedule = _sent(_Requests.get_schedule)
    check_schedule = _sent(_Requests.check_schedule)
    create_schedule = _sent(_Requests.create_schedule)
    update_schedule = _sent(_Requests.update_schedule)
    delete_schedule = _sent(_Requests.delete_schedule)
    get_settings = _sent(_Requests.get_settings)
    save_settings = _sent(_Requests.save_settings)
    browse = _sent(_Requests.browse)
    copy_assets = _sent(_Requests.copy_assets)
    copy_store = _sent(_Requests.copy_store)


class AsyncHttpClient:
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

    async def send(self, call: "Call[M]") -> M:
        """The result of ``call``: its response parsed into its model."""
        return call.result(await self.http.request(call.method, call.path, **call.arguments()))

    list_workflows = _sent_async(_Requests.list_workflows)
    get_workflow = _sent_async(_Requests.get_workflow)
    validate_workflow = _sent_async(_Requests.validate_workflow)
    save_workflow = _sent_async(_Requests.save_workflow)
    list_schemas = _sent_async(_Requests.list_schemas)
    get_schema = _sent_async(_Requests.get_schema)
    asset_history = _sent_async(_Requests.asset_history)
    list_runs = _sent_async(_Requests.list_runs)
    get_run = _sent_async(_Requests.get_run)
    get_node_run = _sent_async(_Requests.get_node_run)
    start_run = _sent_async(_Requests.start_run)
    start_build = _sent_async(_Requests.start_build)
    cancel_run = _sent_async(_Requests.cancel_run)
    events = _sent_async(_Requests.events)
    run_events = _sent_async(_Requests.run_events)
    analytics_overview = _sent_async(_Requests.analytics_overview)
    workflow_analytics = _sent_async(_Requests.workflow_analytics)
    workflow_history = _sent_async(_Requests.workflow_history)
    node_analysis = _sent_async(_Requests.node_analysis)
    workflow_recommendations = _sent_async(_Requests.workflow_recommendations)
    list_recommendations = _sent_async(_Requests.list_recommendations)
    acknowledge = _sent_async(_Requests.acknowledge)
    dismiss = _sent_async(_Requests.dismiss)
    list_escalations = _sent_async(_Requests.list_escalations)
    get_escalation = _sent_async(_Requests.get_escalation)
    act_on_escalation = _sent_async(_Requests.act_on_escalation)
    list_schedules = _sent_async(_Requests.list_schedules)
    get_schedule = _sent_async(_Requests.get_schedule)
    check_schedule = _sent_async(_Requests.check_schedule)
    create_schedule = _sent_async(_Requests.create_schedule)
    update_schedule = _sent_async(_Requests.update_schedule)
    delete_schedule = _sent_async(_Requests.delete_schedule)
    get_settings = _sent_async(_Requests.get_settings)
    save_settings = _sent_async(_Requests.save_settings)
    browse = _sent_async(_Requests.browse)
    copy_assets = _sent_async(_Requests.copy_assets)
    copy_store = _sent_async(_Requests.copy_store)
