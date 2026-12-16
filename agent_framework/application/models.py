"""Pydantic models of the request and response bodies of the use cases.

They are the REST API's contract (``interfaces/api``) and its OpenAPI
description. Request bodies the API checked by hand before (``start_run``,
``start_build``) are validated with them (strict: no coercion, as before);
the others describe the body and the use case still checks it, so the error
messages stay the same. Most responses are the use cases' dicts, described as
JSON objects; ``RunAccepted`` is modelled.
"""

from typing import Any, Dict, Optional

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "AcknowledgeRequest",
    "CancelRequest",
    "CopyAssetsRequest",
    "CopyStoreRequest",
    "DismissRequest",
    "EscalationActionRequest",
    "RunAccepted",
    "ScheduleRequest",
    "StartBuildRequest",
    "StartRunRequest",
]


class StartRunRequest(BaseModel):
    """``POST /api/runs``: run a listed workflow file."""

    model_config = ConfigDict(strict=True)

    file: str = Field(description="A listed workflow file (yours or prebuilt:<file>)")
    input: Dict[str, Any] = Field(default_factory=dict, description="The workflow input")
    dry_run: bool = Field(False, description="Answer task nodes with minimal valid output")


class StartBuildRequest(BaseModel):
    """``POST /api/builds``: build a workflow from a clarified task."""

    model_config = ConfigDict(strict=True)

    task: Dict[str, Any] = Field(description="Task clarifier output")
    dry_run: bool = False


class RunAccepted(BaseModel):
    """The 202 answer to a started run or build."""

    run_id: str


class CancelRequest(BaseModel):
    """``POST /api/runs/{run_id}/cancel``."""

    responder: Optional[str] = Field(None, description="Who cancels (required)")


class AcknowledgeRequest(BaseModel):
    """``POST /api/recommendations/{workflow_id}/acknowledge``."""

    responder: Optional[str] = None


class DismissRequest(BaseModel):
    """``POST /api/recommendations/{workflow_id}/dismiss``."""

    responder: Optional[str] = None
    id: str = Field(description="The recommendation ID")
    value: Optional[float] = Field(None, description="The evidence value it was dismissed at")


class EscalationActionRequest(BaseModel):
    """``POST /api/escalations/{id}/claim|release|resolve``."""

    responder: str = ""
    action: str = Field("", description="The resolving action (resolve)")
    response: Any = Field(None, description="The response the action's schema asks for")
    idempotency_key: Optional[str] = None


class ScheduleRequest(BaseModel):
    """``POST /api/schedules`` (``workflow_file`` and ``cron`` required) and ``PUT`` (any field)."""

    workflow_file: Optional[str] = None
    cron: Optional[str] = None
    timezone: Optional[str] = None
    input: Optional[Dict[str, Any]] = None
    overlap: Optional[str] = Field(None, description="skip or allow")
    enabled: Optional[bool] = None


class CopyAssetsRequest(BaseModel):
    """``POST /api/assets/copy``: copy the latest assets between the store and folders."""

    direction: Optional[str] = Field(None, description="export or import")
    workflows: Optional[str] = None
    schemas: Optional[str] = None
    prompts: Optional[str] = None
    dry_run: bool = False
    author: Optional[str] = None


class CopyStoreRequest(BaseModel):
    """``POST /api/store/copy``: copy the status store to an empty or new store."""

    target: Optional[str] = None
    dry_run: bool = False
