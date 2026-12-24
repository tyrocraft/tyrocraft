"""Lessons of the agent memory: list, propose, review, change and delete them.

Each function takes an :class:`~.context.AppContext` and returns a model of
:mod:`.models`; failures raise an :class:`~.errors.ApplicationError`.
"""

from contextlib import contextmanager
from typing import Any, Iterator, Optional

from ..core.agent_memory import (
    ACTIVE,
    PROPOSED,
    REJECTED,
    LessonConflict,
    NodeMemory,
    checked_lesson,
)
from .analytics import responder_name
from .context import AppContext
from .errors import BadRequest, Conflict, Invalid, NotFound
from .models import DeletedLessons, MemoryLesson, MemoryLessonList


def list_lessons(
    ctx: AppContext, workflow_id: Optional[str] = None, status: Optional[str] = None
) -> MemoryLessonList:
    """The lessons of every workflow or one, newest first; ``status``: active, proposed
    or rejected.

    Raises:
        BadRequest: Another status
    """
    if status not in (None, ACTIVE, PROPOSED, REJECTED):
        raise BadRequest(f"status must be {ACTIVE}, {PROPOSED} or {REJECTED}")
    with ctx.status() as logger:
        memory = NodeMemory(store=logger.store)
        found = memory.lessons(workflow_id)
        old = memory.count_old(workflow_id)
    return MemoryLessonList(
        lessons=[MemoryLesson.model_validate(m) for m in found if status in (None, m["status"])],
        proposed_count=sum(m["status"] == PROPOSED for m in found),
        old_count=old,
    )


def propose_lesson(
    ctx: AppContext, run_id: str, node_id: str, lesson: str, proposed_by: Any
) -> MemoryLesson:
    """Propose a lesson for a task node, from what it did in a run. It is not used before a
    person approves it; one proposed before is returned as it is (``status``).

    Raises:
        NotFound: No such run, or no task node of that id ran in it
        Invalid: An empty or too long lesson, or no name of who proposes it
    """
    proposed_by = responder_name(proposed_by)
    with ctx.status() as logger:
        run = logger.get_run(run_id)
    if run is None:
        raise NotFound(f"No run '{run_id}'")
    ran = [n for n in run.nodes or [] if n.node_id == node_id and n.node_type == "task"]
    if not ran or not run.workflow_id:
        raise NotFound(f"No task node '{node_id}' ran in run '{run_id}'")
    with _changing(ctx) as memory:
        proposed = memory.propose(
            run.workflow_id,
            node_id,
            checked_lesson(lesson),
            run_id,
            ran[-1].node_run_id,
            proposed_by,
        )
    return MemoryLesson.model_validate(proposed)


def review_lesson(
    ctx: AppContext, lesson_id: str, verb: str, responder: Any, text: Optional[str] = None
) -> MemoryLesson:
    """Approve a proposed lesson (``text``: in other words) or reject it.

    Raises:
        NotFound: No such lesson or verb
        Conflict: It was approved or rejected before
        Invalid: No responder name, or an empty or too long text
    """
    if verb not in ("approve", "reject"):
        raise NotFound(f"Unknown action '{verb}'")
    responder = responder_name(responder)
    with _changing(ctx) as memory:
        lesson = memory.review(lesson_id, verb == "approve", responder, text)
    return MemoryLesson.model_validate(lesson)


def change_lesson(
    ctx: AppContext, lesson_id: str, text: Optional[str] = None, pinned: Optional[bool] = None
) -> MemoryLesson:
    """Change the text of a lesson in use, or pin or unpin it.

    Raises:
        NotFound: No such lesson
        Conflict: It is not in use
        Invalid: An empty or too long text
    """
    with _changing(ctx) as memory:
        lesson = memory.change(lesson_id, text, pinned)
    return MemoryLesson.model_validate(lesson)


def delete_lesson(ctx: AppContext, lesson_id: str) -> DeletedLessons:
    """Delete a lesson (``NotFound`` if there is none)."""
    with _changing(ctx) as memory:
        if not memory.delete(lesson_id):
            raise KeyError(lesson_id)
    return DeletedLessons(deleted=1)


def delete_old_lessons(ctx: AppContext, workflow_id: Optional[str] = None) -> DeletedLessons:
    """Delete the lessons of the first format, of every workflow or one: they may quote
    output values and are never used."""
    with _changing(ctx) as memory:
        return DeletedLessons(deleted=memory.delete_old(workflow_id))


@contextmanager
def _changing(ctx: AppContext) -> Iterator[NodeMemory]:
    """The memory in a transaction of the store that runs write to."""
    store = ctx.run_store()
    try:
        with store.transaction():
            store.refresh()
            yield NodeMemory(store=store)
    except KeyError:
        raise NotFound("No such lesson") from None
    except LessonConflict as error:
        raise Conflict(str(error)) from None
    except ValueError as error:
        raise Invalid(str(error)) from None
