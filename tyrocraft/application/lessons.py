"""Lessons of the agent memory: list, propose, review, change and delete them.

Each function takes an :class:`~.context.AppContext` and returns a model of
:mod:`.models`; failures raise an :class:`~.errors.ApplicationError`.
"""

from contextlib import contextmanager
from typing import Any, Collection, Dict, Iterator, List, Optional

from ..core.agent_memory import (
    ACTIVE,
    OPEN,
    PROPOSED,
    REJECTED,
    LessonConflict,
    NodeMemory,
    checked_lesson,
)
from ..core.decisions import LESSON, LESSON_CHANGE, Proposer, held_back, source_of
from .analytics import responder_name
from .context import AppContext
from .errors import BadRequest, Conflict, Invalid, NotFound
from .models import DeletedLessons, MemoryLesson, MemoryLessonList

#: Filter of :func:`list_lessons`: what a person has to decide on
WAITING = "waiting"


def list_lessons(
    ctx: AppContext, workflow_id: Optional[str] = None, status: Optional[str] = None
) -> MemoryLessonList:
    """The lessons of every workflow or one, newest first; ``status``: active, proposed,
    rejected, or waiting (for a person: proposed, or with an open change; as the Inbox
    shows them, without what is held back).

    Raises:
        BadRequest: Another status
    """
    if status not in (None, ACTIVE, PROPOSED, REJECTED, WAITING):
        raise BadRequest(f"status must be {ACTIVE}, {PROPOSED}, {REJECTED} or {WAITING}")
    with ctx.status() as logger:
        memory = NodeMemory(store=logger.store)
        found = memory.lessons(workflow_id)
        old = memory.count_old(workflow_id)
        held = held_back(logger.store, workflow_id, **ctx.hold_back_options())
    inbox = (_inbox_lesson(m, held.get(m["workflow_id"], ())) for m in found)
    waiting = [m for m in inbox if m is not None]
    shown = waiting if status == WAITING else [m for m in found if status in (None, m["status"])]
    return MemoryLessonList(
        lessons=[MemoryLesson.model_validate(m) for m in shown],
        waiting_count=len(waiting),
        proposed_count=sum(m["status"] == PROPOSED for m in found),
        old_count=old,
    )


def _inbox_lesson(lesson: Dict[str, Any], held: Collection[Proposer]) -> Optional[Dict[str, Any]]:
    """The lesson as the Inbox shows it: None if nothing about it waits for a person or its
    source is ``held`` back, and without an open change whose source is."""
    change = lesson.get("proposed_change") or {}
    if change.get("status") == OPEN:
        source = source_of(change.get("proposed_by"))
        if (LESSON_CHANGE, change["action"], source) not in held:
            return lesson
        lesson = {**lesson, "proposed_change": None}
    proposed = lesson["status"] == PROPOSED
    source = source_of(lesson.get("proposed_by"))
    return lesson if proposed and (LESSON, LESSON, source) not in held else None


def propose_lesson(
    ctx: AppContext, run_id: str, node_id: str, lesson: str, proposed_by: Any
) -> MemoryLesson:
    """Propose a lesson for a task node, from what it did in a run. It is not used before a
    person approves it; one proposed before is returned as it is (``status``).

    Raises:
        NotFound: No such run, or no task node of that id ran in it
        Invalid: An empty or too long lesson, or no name of who proposes it
    """
    proposed_by = responder_name(proposed_by, proposal=True)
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


def propose_lesson_change(
    ctx: AppContext,
    lesson_id: str,
    action: str,
    reason: str,
    proposed_by: Any,
    text: Optional[str] = None,
    duplicates: Optional[List[str]] = None,
) -> MemoryLesson:
    """Propose to reword, merge or delete a lesson in use, or to approve or reject a
    proposed one (see :meth:`NodeMemory.propose_change`). A person decides.

    Raises:
        NotFound: No such lesson, or duplicate
        Conflict: Its status doesn't allow this, or another change waits
        Invalid: A request that doesn't fit the action, or no name of who proposes it
    """
    proposed_by = responder_name(proposed_by, proposal=True)
    with _changing(ctx) as memory:
        lesson = memory.propose_change(
            lesson_id, action, reason, proposed_by, text, duplicates or ()
        )
    return MemoryLesson.model_validate(lesson)


def review_lesson_change(
    ctx: AppContext,
    lesson_id: str,
    change_id: str,
    verb: str,
    responder: Any,
    text: Optional[str] = None,
) -> MemoryLesson:
    """Accept a lesson change (``text``: with other words) or decline it.

    Raises:
        NotFound: No such lesson or verb
        Conflict: That change doesn't wait any more
        Invalid: No responder name, or an empty or too long text
    """
    if verb not in ("accept", "decline"):
        raise NotFound(f"Unknown action '{verb}'")
    responder = responder_name(responder)
    with _changing(ctx) as memory:
        lesson = memory.review_change(lesson_id, change_id, verb == "accept", responder, text)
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
