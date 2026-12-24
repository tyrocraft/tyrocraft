"""Lessons of the agent memory."""

from typing import Optional

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from ...application import lessons as lessons_uc
from ...application.errors import BadRequest
from ...application.models import (
    DeletedLessons,
    LessonChangeRequest,
    LessonProposalRequest,
    LessonReviewRequest,
    LessonSuggestionRequest,
    MemoryLesson,
    MemoryLessonList,
)
from .base import Ctx, body, request_model, returns

router = APIRouter(prefix="/api", tags=["lessons"])


@router.get("/lessons", **returns(MemoryLessonList))
async def list_lessons(
    ctx: Ctx, workflow_id: Optional[str] = None, status: Optional[str] = None
) -> MemoryLessonList:
    """The lessons of every workflow or one, newest first, and how many wait for approval."""
    return await run_in_threadpool(lessons_uc.list_lessons, ctx, workflow_id, status)


@router.post("/lessons", **returns(MemoryLesson), openapi_extra=body(LessonProposalRequest))
async def propose_lesson(request: Request, ctx: Ctx) -> MemoryLesson:
    """Propose a lesson for a task node, from what it did in a run, for a person to approve."""
    refused = BadRequest("Send a JSON object with run_id, node_id, lesson and proposed_by")
    new = await request_model(request, LessonProposalRequest, refused)
    return await run_in_threadpool(
        lessons_uc.propose_lesson, ctx, new.run_id, new.node_id, new.lesson, new.proposed_by
    )


@router.delete("/lessons/old", **returns(DeletedLessons))
async def delete_old_lessons(ctx: Ctx, workflow_id: Optional[str] = None) -> DeletedLessons:
    """Delete the lessons of the first format, which may quote output values."""
    return await run_in_threadpool(lessons_uc.delete_old_lessons, ctx, workflow_id)


@router.put(
    "/lessons/{lesson_id}", **returns(MemoryLesson), openapi_extra=body(LessonChangeRequest)
)
async def change_lesson(lesson_id: str, request: Request, ctx: Ctx) -> MemoryLesson:
    """Change the text of a lesson in use, or pin or unpin it."""
    refused = BadRequest("Send a JSON object with text, pinned or both")
    change = await request_model(request, LessonChangeRequest, refused)
    return await run_in_threadpool(
        lessons_uc.change_lesson, ctx, lesson_id, change.text, change.pinned
    )


@router.delete("/lessons/{lesson_id}", **returns(DeletedLessons))
async def delete_lesson(lesson_id: str, ctx: Ctx) -> DeletedLessons:
    """Delete a lesson."""
    return await run_in_threadpool(lessons_uc.delete_lesson, ctx, lesson_id)


@router.post(
    "/lessons/{lesson_id}/suggestions",
    **returns(MemoryLesson),
    openapi_extra=body(LessonSuggestionRequest),
)
async def suggest_lesson_change(lesson_id: str, request: Request, ctx: Ctx) -> MemoryLesson:
    """Suggest to reword, merge, delete, approve or reject a lesson, for a person to decide."""
    refused = BadRequest(
        "Send a JSON object with action, reason, proposed_by and, for some, text or duplicates"
    )
    new = await request_model(request, LessonSuggestionRequest, refused)
    return await run_in_threadpool(
        lessons_uc.suggest_lesson_change,
        ctx,
        lesson_id,
        new.action,
        new.reason,
        new.proposed_by,
        new.text,
        new.duplicates,
    )


@router.post(
    "/lessons/{lesson_id}/suggestions/{suggestion_id}/{verb}",
    **returns(MemoryLesson),
    openapi_extra=body(LessonReviewRequest),
)
async def review_suggestion(
    lesson_id: str, suggestion_id: str, verb: str, request: Request, ctx: Ctx
) -> MemoryLesson:
    """Accept or decline a suggested change of a lesson."""
    refused = BadRequest("Send a JSON object with responder and, to accept, text")
    review = await request_model(request, LessonReviewRequest, refused)
    return await run_in_threadpool(
        lessons_uc.review_suggestion,
        ctx,
        lesson_id,
        suggestion_id,
        verb,
        review.responder,
        review.text,
    )


@router.post(
    "/lessons/{lesson_id}/{verb}",
    **returns(MemoryLesson),
    openapi_extra=body(LessonReviewRequest),
)
async def review_lesson(lesson_id: str, verb: str, request: Request, ctx: Ctx) -> MemoryLesson:
    """Approve or reject a proposed lesson."""
    refused = BadRequest("Send a JSON object with responder and, to approve, text")
    review = await request_model(request, LessonReviewRequest, refused)
    return await run_in_threadpool(
        lessons_uc.review_lesson, ctx, lesson_id, verb, review.responder, review.text
    )
