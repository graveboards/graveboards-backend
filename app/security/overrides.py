"""Authorization override functions for queue and resource access control."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.database.models import Queue, Request
from app.database.queue_access import is_queue_owner_or_manager
from app.exceptions import NotFound
from app.utils import get_nested_value

if TYPE_CHECKING:
    from app.database import PostgresqlDB


async def matching_user_id_override(
    authenticated_user_id_lookup: str = "user",
    resource_user_id_lookup: str = "user_id",
    **kwargs: Any,
) -> bool:
    """Override authorization when authenticated and resource user IDs match.

    Extracts both IDs from provided keyword arguments and returns ``True`` if they are
    equal and non-null.

    Returns:
    -------
        ``True`` if user IDs match; otherwise ``False``.
    """
    authenticated_user_id = get_nested_value(kwargs, authenticated_user_id_lookup)
    resource_user_id = get_nested_value(kwargs, resource_user_id_lookup)

    return (
        authenticated_user_id == resource_user_id
        and authenticated_user_id is not None
        and resource_user_id is not None
    )


async def queue_owner_override(
    db: PostgresqlDB,
    authenticated_user_id_lookup: str = "user",
    from_request: bool = False,
    **kwargs: Any,
) -> bool:
    """Override authorization if the authenticated user owns the queue.

    Resolves queue ownership either directly from ``queue_id`` or indirectly through a
    ``request_id``.

    Args:
        db:
            Active database interface.
        authenticated_user_id_lookup:
            Key/path for authenticated user ID.
        from_request:
            Whether ownership should be resolved via Request -> Queue.
        **kwargs:
            Additional keyword arguments including ``queue_id`` or ``request_id``.

    Returns:
    -------
        ``True`` if the authenticated user owns the queue; otherwise ``False``.
    """
    authenticated_user_id = get_nested_value(kwargs, authenticated_user_id_lookup)

    if not from_request:
        queue = await db.get(Queue, id=kwargs["queue_id"])
    else:
        request = await db.get(Request, id=kwargs["request_id"], _include={"queue": True})
        if request is None:
            return False
        queue = request.queue

    if queue is None:
        return False

    return bool(authenticated_user_id == queue.user_id)


async def queue_manager_or_requester_override(
    db: PostgresqlDB,
    authenticated_user_id_lookup: str = "user",
    **kwargs: Any,
) -> bool:
    """Override authorization for the queue's staff or the user who made the request.

    Args:
        db:
            Active database interface.
        authenticated_user_id_lookup:
            Key/path for authenticated user ID.
        **kwargs:
            Additional keyword arguments including ``request_id``.

    Returns:
    -------
        ``True`` if the authenticated user owns or manages the request's queue, or made
        the request; otherwise ``False``.

    Raises:
    ------
        NotFound:
            If the request does not exist, so the endpoint can answer 404 instead of
            confirming existence to some callers and not others.
    """
    request = await db.get(Request, id=kwargs["request_id"], _include={"queue": True})

    if request is None:
        raise NotFound(f"Request with ID '{kwargs['request_id']}' not found")

    authenticated_user_id = get_nested_value(kwargs, authenticated_user_id_lookup)

    if request.user_id == authenticated_user_id:
        return True

    return await is_queue_owner_or_manager(db, request.queue_id, authenticated_user_id)


async def queue_manager_override(
    db: PostgresqlDB,
    authenticated_user_id_lookup: str = "user",
    from_request: bool = False,
    **kwargs: Any,
) -> bool:
    """Override authorization if the authenticated user owns or manages the queue.

    Same resolution as ``queue_owner_override`` (direct ``queue_id`` or indirect via
    ``request_id``), but also accepts queue managers, not just the single owner.

    Args:
        db:
            Active database interface.
        authenticated_user_id_lookup:
            Key/path for authenticated user ID.
        from_request:
            Whether ownership should be resolved via Request -> Queue.
        **kwargs:
            Additional keyword arguments including ``queue_id`` or ``request_id``.

    Returns:
    -------
        ``True`` if the authenticated user owns or manages the queue; otherwise ``False``.
    """
    authenticated_user_id = get_nested_value(kwargs, authenticated_user_id_lookup)

    if not from_request:
        if "queue_id" not in kwargs:
            raise ValueError("queue_id must be provided in kwargs when from_request=False")
        queue_id = kwargs["queue_id"]
    else:
        if "request_id" not in kwargs:
            raise ValueError("request_id must be provided in kwargs when from_request=True")
        request = await db.get(Request, id=kwargs["request_id"], _include={"queue": True})
        if request is None:
            return False
        queue_id = request.queue.id if request.queue else None

    if queue_id is None:
        return False

    return await is_queue_owner_or_manager(db, queue_id, authenticated_user_id)
