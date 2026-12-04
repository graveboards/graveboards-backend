"""Request status changes: who may make them and how they are applied."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from connexion.exceptions import Forbidden
from sqlalchemy.sql import update

from app.database.enums import RequestStatus
from app.database.models import (
    BeatmapsetSnapshot,
    Profile,
    Queue,
    Request,
    RequestStatusEvent,
)
from app.database.queue_access import is_queue_owner_or_manager
from app.exceptions import BadRequest, Conflict
from app.utils import aware_utcnow

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.database import PostgresqlDB

__all__ = [
    "NOMINATOR_GROUPS",
    "RANKED_BEATMAPSET_STATUSES",
    "can_nominate_snapshot",
    "change_request_status",
    "is_eligible_nominator",
    "status_change_denial",
    "transition_requests",
]

# osu! group identifiers whose members can nominate beatmapsets.
NOMINATOR_GROUPS = frozenset({"nat", "bng", "bng_limited"})

# osu! statuses after which a beatmapset can no longer be requested.
RANKED_BEATMAPSET_STATUSES = frozenset({"ranked", "approved", "qualified", "loved"})

_STATUS_MOVED = "The request's status changed in the meantime; reload and try again"


def is_eligible_nominator(
    groups: Sequence[Mapping[str, Any]] | None, modes: Collection[str]
) -> bool:
    """Whether osu! group memberships allow nominating a set with any of ``modes``."""
    return any(
        group.get("identifier") in NOMINATOR_GROUPS
        and not set(modes).isdisjoint(group.get("playmodes") or ())
        for group in groups or ()
    )


async def can_nominate_snapshot(
    db: PostgresqlDB, user_id: int, beatmapset_snapshot_id: int
) -> bool:
    """Whether the user can nominate the beatmapset captured in the snapshot.

    Based on the groups in the user's stored osu! profile.
    """
    profile = await db.get(Profile, user_id=user_id)

    if profile is None or not profile.groups:
        return False

    snapshot = await db.get(
        BeatmapsetSnapshot, id=beatmapset_snapshot_id, _include={"beatmap_snapshots": True}
    )

    if snapshot is None:
        return False

    return is_eligible_nominator(
        profile.groups, {beatmap.mode for beatmap in snapshot.beatmap_snapshots}
    )


def status_change_denial(
    current: int,
    target: int,
    *,
    is_queue_staff: bool,
    is_requester: bool,
    cancelled_by_requester: bool,
    can_nominate: bool,
) -> str | None:
    """Explain why a manual status change is not allowed.

    Args:
        current:
            The request's status.
        target:
            The status to set.
        is_queue_staff:
            Whether the caller owns or manages the queue, or is an admin.
        is_requester:
            Whether the caller made the request.
        cancelled_by_requester:
            Whether the request's current status was set by its requester.
        can_nominate:
            Whether the caller belongs to an osu! group that can nominate the set.

    Returns:
    -------
        ``None`` if the change is allowed; otherwise the reason it is not.
    """
    if target == RequestStatus.CANCELLED:
        if is_requester and current == RequestStatus.PENDING:
            return None
        if is_queue_staff:
            if current != RequestStatus.PENDING:
                return None
            return "Only the requester can cancel a pending request; reject it instead"
        if is_requester:
            return "You can only cancel your request while it is pending"

    if is_queue_staff:
        if target == RequestStatus.NOMINATED and not can_nominate:
            return (
                "Only members of an osu! group that can nominate this beatmapset's game "
                "modes can mark it as nominated"
            )
        return None

    if (
        is_requester
        and current == RequestStatus.CANCELLED
        and target == RequestStatus.PENDING
        and cancelled_by_requester
    ):
        return None

    return "You are not authorized to set this status"


async def change_request_status(
    db: PostgresqlDB,
    request_: Request,
    status: RequestStatus,
    caller_user_id: int,
    *,
    from_status: int | None = None,
) -> None:
    """Apply a manual status change if the caller is allowed to make it.

    Raises:
    ------
        Forbidden:
            If the caller may not make this change.
        BadRequest:
            If the request cannot be reopened because its queue is closed or its
            beatmapset is already ranked.
        Conflict:
            If the request's status changed while this change was being checked.
    """
    if from_status is not None and from_status != request_.status:
        raise Conflict(_STATUS_MOVED)

    is_queue_staff = await is_queue_owner_or_manager(db, request_.queue_id, caller_user_id)
    can_nominate = (
        status == RequestStatus.NOMINATED
        and is_queue_staff
        and await can_nominate_snapshot(db, caller_user_id, request_.beatmapset_snapshot_id)
    )
    denial = status_change_denial(
        request_.status,
        status,
        is_queue_staff=is_queue_staff,
        is_requester=request_.user_id == caller_user_id,
        cancelled_by_requester=request_.status_changed_by_user_id == request_.user_id,
        can_nominate=can_nominate,
    )

    if denial:
        raise Forbidden(detail=denial)

    if status == RequestStatus.PENDING and request_.status == RequestStatus.CANCELLED:
        await _ensure_reopenable(db, request_)

    async with db.session() as session:
        changed = await transition_requests(
            session,
            [request_.id],
            from_status=request_.status,
            to_status=status,
            actor_user_id=caller_user_id,
        )

    if not changed:
        raise Conflict(_STATUS_MOVED)


async def _ensure_reopenable(db: PostgresqlDB, request_: Request) -> None:
    """Refuse to reopen a request on a closed queue or an already-ranked beatmapset."""
    queue = await db.get(Queue, id=request_.queue_id)

    if queue is None or not queue.is_open:
        raise Forbidden("The queue is closed; the request cannot be reopened")

    snapshot = await db.get(BeatmapsetSnapshot, id=request_.beatmapset_snapshot_id)

    if snapshot is not None and snapshot.status in RANKED_BEATMAPSET_STATUSES:
        raise BadRequest(f"The beatmapset is already {snapshot.status} on osu!")


async def transition_requests(
    session: AsyncSession,
    request_ids: Sequence[int],
    *,
    from_status: int,
    to_status: int,
    actor_user_id: int | None,
    rejection_reason: str | None = None,
) -> list[int]:
    """Move requests that still have ``from_status`` to ``to_status`` and record it.

    Requests whose status has changed in the meantime are left alone.

    Returns:
    -------
        The IDs of the requests that were changed.
    """
    stmt = (
        update(Request)
        .where(Request.id.in_(request_ids), Request.status == from_status)
        .values(
            status=to_status,
            status_changed_by_user_id=actor_user_id,
            rejection_reason=rejection_reason,
            updated_at=aware_utcnow(),
        )
        .returning(Request.id)
    )
    changed = list((await session.execute(stmt)).scalars().all())
    session.add_all(
        RequestStatusEvent(
            request_id=request_id,
            from_status=from_status,
            to_status=to_status,
            actor_user_id=actor_user_id,
            reason=rejection_reason,
        )
        for request_id in changed
    )

    return changed
