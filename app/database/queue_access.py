"""Queue and queue-owned resource read-visibility and ownership authorization."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy.sql import and_, false, or_, true

from app.database.models import Queue, Request, User
from app.database.roles import is_admin

if TYPE_CHECKING:
    from sqlalchemy.sql.elements import ColumnElement

    from app.database import PostgresqlDB


async def queue_visibility_where(
    db: PostgresqlDB, caller_user_id: int | None
) -> ColumnElement[Any]:
    """Build a WHERE condition restricting queues to what a caller may see in a listing.

    Queue.visibility: 0 = public (everyone), 1 = unlisted (excluded from listings/
    search, but directly fetchable by ID), 2 = private (owner/managers only,
    everywhere). A caller always sees their own owned or managed queues regardless
    of visibility, since listings double as "my queues" views. Admins bypass this
    filtering entirely and see every queue.
    """
    if await is_admin(db, caller_user_id):
        return true()

    if caller_user_id is None:
        return Queue.visibility == 0

    return or_(
        Queue.visibility == 0,
        Queue.user_id == caller_user_id,
        Queue.managers.any(User.id == caller_user_id),
    )


async def request_visibility_where(
    db: PostgresqlDB,
    caller_user_id: int | None,
    *,
    queue_id: int | None = None,
) -> ColumnElement[Any]:
    """Build a WHERE condition restricting requests to what the caller may read.

    Requests have no visibility of their own; they inherit their queue's. A caller
    always sees their own submissions, which keeps the "my requests" listing intact
    for unlisted and private queues. Without a pinned queue the listing policy keeps
    other unlisted queues out of discovery. A pinned queue is a direct fetch by ID,
    so unlisted queues are readable there too; private queues still require
    ownership, management, or admin for the full set.
    """
    if queue_id is None:
        visible_queues = await queue_visibility_where(db, caller_user_id)
        if caller_user_id is None:
            return Request.queue.has(visible_queues)

        return or_(
            Request.user_id == caller_user_id,
            Request.queue.has(visible_queues),
        )

    queue = await db.get(Queue, id=queue_id)
    if queue is not None and await can_read_queue(db, queue, caller_user_id):
        return Request.queue_id == queue_id

    if caller_user_id is not None:
        return and_(Request.queue_id == queue_id, Request.user_id == caller_user_id)

    return false()


async def can_read_request(
    db: PostgresqlDB,
    request: Request,
    caller_user_id: int | None,
) -> bool:
    """Whether a caller may read a specific request and its nested data.

    The submitter may always read their own request. Otherwise a request inherits
    its queue's read policy.
    """
    if caller_user_id is not None and request.user_id == caller_user_id:
        return True

    queue = await db.get(Queue, id=request.queue_id)
    return queue is not None and await can_read_queue(db, queue, caller_user_id)


async def can_read_queue(
    db: PostgresqlDB,
    queue: Queue,
    caller_user_id: int | None,
) -> bool:
    """Whether a caller may read a specific queue and its nested rule endpoints.

    Centralizes read authorization so the queue endpoint and every nested rule endpoint
    apply the same policy. Public (0) and unlisted (1) queues are readable by
    anyone holding the ID; private (2) queues are readable only by the owner, managers,
    or admins.
    """
    if queue.visibility != 2:
        return True

    return await is_queue_owner_or_manager(db, queue.id, caller_user_id)


async def is_queue_owner_or_manager(
    db: PostgresqlDB,
    queue_id: int,
    caller_user_id: int | None,
) -> bool:
    """Check whether ``caller_user_id`` owns, manages, or (as an admin) may access the given queue."""
    if await is_admin(db, caller_user_id):
        return True

    if caller_user_id is None:
        return False

    match = await db.get(
        Queue,
        id=queue_id,
        _where=or_(Queue.user_id == caller_user_id, Queue.managers.any(User.id == caller_user_id)),
    )

    return match is not None
