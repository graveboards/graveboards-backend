"""Re-exports for the requests v1 API."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from connexion import request
from connexion.exceptions import Forbidden
from structlog.contextvars import get_contextvars

from api.decorators import api_query
from api.grouping import grouped_response
from api.utils import (
    bleach_body,
    build_pydantic_include,
    exact_int_value,
    filter_nested_queue_rules,
)

if TYPE_CHECKING:
    from api.http_types import APIResponse
    from app.database import PostgresqlDB
from app.database.enums import RequestStatus, RoleName
from app.database.models import ModelClass, Queue, Request
from app.database.queue_access import (
    can_read_queue,
    can_read_request,
    is_queue_owner_or_manager,
    request_visibility_where,
)
from app.database.request_status import (
    can_nominate_snapshot,
    status_change_denial,
    transition_requests,
)
from app.database.roles import is_admin
from app.database.rules.context import ExecutionContext, parse_osu_beatmapset
from app.database.rules.engine.phase1_runner import Phase1Runner
from app.database.rules.engine.stateful import reserve_stateful_rules, rollback_reservations
from app.database.rules.validators.metadata import (
    BeatmapStatsProvider,
    CreatorIdentityProvider,
    DurationProvider,
    SongIdentityProvider,
)
from app.database.schemas import RequestSchema
from app.exceptions import BadRequest, Conflict, NotFound
from app.observability.logging import get_logger
from app.osu_api import OsuAPIClient
from app.redis_client import ChannelName, Namespace, RedisClient
from app.redis_client.models import QueueRequestHandlerTask
from app.security import role_authorization, with_authenticated_user_id
from app.security.overrides import queue_manager_or_requester_override, queue_owner_override
from app.spec import get_include_schema

from . import tasks

__all__ = ["delete", "get", "patch", "post", "search", "tasks"]

_METADATA_PROVIDERS = {
    "song_identity": SongIdentityProvider,
    "beatmap_stats": BeatmapStatsProvider,
    "creator_identity": CreatorIdentityProvider,
    "duration": DurationProvider,
}

logger = get_logger(__name__)


@with_authenticated_user_id()
@api_query(ModelClass.REQUEST, many=True)
async def search(_caller_user_id: int | None = None, **kwargs: Any) -> APIResponse:
    """Search for queue requests.

    Returns:
        Tuple of (requests data, status code, headers).
    """
    db: PostgresqlDB = request.state.db

    queue_id = kwargs.get("queue_id")
    if queue_id is None:
        queue_id = exact_int_value((kwargs.get("_filters") or {}).get("queue_id"))
    where = await request_visibility_where(db, _caller_user_id, queue_id=queue_id)

    grouped = await grouped_response(db, Request, RequestSchema, kwargs, where=where)
    if grouped is not None:
        return grouped

    requests = await db.get_many(Request, _where=where, **kwargs)

    if not requests:
        return [], 200, {"Content-Type": "application/json"}

    include = build_pydantic_include(
        obj=requests[0],
        include_schema=get_include_schema(ModelClass.REQUEST),
        request_include=kwargs.get("_include"),
    )

    requests_data = [
        filter_nested_queue_rules(
            RequestSchema.model_validate(request_).model_dump(include=include)
        )
        for request_ in requests
    ]

    return requests_data, 200, {"Content-Type": "application/json"}


@with_authenticated_user_id()
@api_query(ModelClass.REQUEST)
async def get(request_id: int, _caller_user_id: int | None = None, **kwargs: Any) -> APIResponse:
    """Get a single request by ID.

    Returns:
        Tuple of (request data, status code, headers).
    """
    db: PostgresqlDB = request.state.db

    request_ = await db.get(Request, id=request_id, **kwargs)

    if not request_ or not await can_read_request(db, request_, _caller_user_id):
        raise NotFound(f"Request with ID '{request_id}' not found")

    include = build_pydantic_include(
        obj=request_,
        include_schema=get_include_schema(ModelClass.REQUEST),
        request_include=kwargs.get("_include"),
    )

    request_data = filter_nested_queue_rules(
        RequestSchema.model_validate(request_).model_dump(include=include)
    )

    return request_data, 200, {"Content-Type": "application/json"}


@with_authenticated_user_id()
async def post(
    body: dict[str, Any],
    _caller_user_id: int | None = None,
    **_kwargs: Any,
) -> APIResponse:
    """Submit a new request to a queue.

    Returns:
        Tuple of (message and task ID, status code, headers).
    """
    rc: RedisClient = request.state.rc
    db: PostgresqlDB = request.state.db

    beatmapset_id = body["beatmapset_id"]
    queue_id = body["queue_id"]
    queue = await db.get(Queue, id=queue_id)

    if not queue or not await can_read_queue(db, queue, _caller_user_id):
        raise NotFound(f"The queue with ID '{queue_id}' not found")

    if not queue.is_open:
        raise Forbidden(f"The queue '{queue.name}' is closed")

    if _caller_user_id is None:
        raise Forbidden("Authenticated user could not be determined")
    if await is_admin(db, _caller_user_id):
        user_id = body.get("user_id") or _caller_user_id
    elif queue.enforce_user_id_match:
        submitted_user_id = body.get("user_id")

        if submitted_user_id is not None and submitted_user_id != _caller_user_id:
            raise Forbidden("You may not submit a request on behalf of another user")

        user_id = _caller_user_id
    else:
        user_id = body.get("user_id") or _caller_user_id

    body["user_id"] = user_id

    if await db.get(Request, beatmapset_id=beatmapset_id, queue_id=queue_id):
        raise Conflict(
            f"The request with beatmapset ID '{beatmapset_id}' already exists in queue '{queue.name}'"
        )

    async with OsuAPIClient(rc) as oac:
        beatmapset_dict = await oac.get_beatmapset(beatmapset_id)

    if (status := beatmapset_dict["status"]) in {"ranked", "approved", "qualified", "loved"}:
        raise BadRequest(f"The beatmapset is already {status} on osu!")

    active_rules, rule_context = await _run_phase1_checks(
        queue_id=queue_id,
        user_id=user_id,
        beatmapset=beatmapset_dict,
        db=db,
        rc=rc,
    )

    ctx = get_contextvars()
    task = QueueRequestHandlerTask(**body, http_request_id=ctx.get("request_id", ""))
    task_hash_name = Namespace.QUEUE_REQUEST_HANDLER_TASK.hash_name(task.hashed_id)  # type: ignore[arg-type]

    logger.debug(
        f"POST /requests: creating handler task hashed_id={task.hashed_id}, "
        f"hash_name={task_hash_name}, queue_id={queue_id}, beatmapset_id={beatmapset_id}"
    )

    if await rc.exists(task_hash_name):
        serialized_existing_task = await rc.hgetall(task_hash_name)
        existing_task = QueueRequestHandlerTask.deserialize(serialized_existing_task)
        logger.debug(
            f"POST /requests: task already exists at {task_hash_name}, "
            f"keys={list(serialized_existing_task.keys())}, "
            f"failed_at={existing_task.failed_at}"
        )

        if existing_task.failed_at:
            logger.debug(f"POST /requests: deleting existing failed task at {task_hash_name}")
            await rc.delete(task_hash_name)
        else:
            raise Conflict(
                f"The request with beatmapset ID '{beatmapset_id}' in queue '{queue.name}' is currently being processed"
            )

    reservations = await reserve_stateful_rules(active_rules, rule_context)

    try:
        await rc.hset(task_hash_name, mapping=task.serialize())
        logger.debug(
            f"POST /requests: stored task at {task_hash_name}, publishing to {ChannelName.QUEUE_REQUEST_HANDLER_TASKS.value}"
        )
        await rc.publish(ChannelName.QUEUE_REQUEST_HANDLER_TASKS.value, task.hashed_id)  # type: ignore[arg-type]
        logger.debug(f"POST /requests: published job_id={task.hashed_id}")
    except Exception:
        await rollback_reservations(reservations, rule_context)
        raise

    return (
        {"message": "Request submitted and queued for processing!", "task_id": task.hashed_id},
        202,
        {"Content-Type": "application/json"},
    )


async def _run_phase1_checks(
    queue_id: int,
    user_id: int,
    beatmapset: dict[str, Any],
    db: PostgresqlDB,
    rc: RedisClient,
) -> tuple[list[Any], ExecutionContext]:
    """Run pure Phase-1 eligibility checks and return the active rules and context.

    The returned rules/context are reused by the caller to reserve stateful rule state
    after the request is successfully enqueued.
    """
    from app.database.crud.rules import RuleCRUD

    rule_crud = RuleCRUD()
    async with db.session() as session:
        rules = await rule_crud.get_rules(queue_id, only_active=True, session=session)

    beatmapset_obj, beatmaps = parse_osu_beatmapset(beatmapset)

    context = ExecutionContext(
        queue_id=queue_id,
        user_id=user_id,
        beatmapset=beatmapset_obj,
        beatmaps=beatmaps,
        db=db,
        redis=rc,
        metadata_providers=_METADATA_PROVIDERS,
    )

    runner = Phase1Runner()
    await runner.run(rules, context)

    return rules, context


_STATUS_MOVED = "The request's status changed in the meantime; reload and try again"


# Team policy: queue managers (and owners/admins) may change the status of requests
# on queues they manage - the one queue action a manager is allowed. Requesters may
# cancel or reopen their own request. Which statuses each may set is decided by
# `status_change_denial`. The body is whitelisted to `status` only.
@with_authenticated_user_id()
@role_authorization(RoleName.ADMIN, override=queue_manager_or_requester_override)
async def patch(
    request_id: int,
    body: dict[str, Any],
    from_status: int | None = None,
    _caller_user_id: int | None = None,
    **_kwargs: Any,
) -> APIResponse:
    """Update the status of a request.

    Returns:
        Tuple of (message, status code, headers).
    """
    db: PostgresqlDB = request.state.db

    body = bleach_body(body, whitelisted_keys={"status"})

    request_ = await db.get(Request, id=request_id)

    if not request_:
        raise NotFound(f"Request with ID '{request_id}' not found")

    status = body.get("status")

    if status is not None and status != request_.status:
        if _caller_user_id is None:
            raise Forbidden("Authenticated user could not be determined")

        # The caller chose the new status while looking at an older one.
        if from_status is not None and from_status != request_.status:
            raise Conflict(_STATUS_MOVED)

        await _change_status(db, request_, RequestStatus(status), _caller_user_id)

    return {"message": "Request updated successfully!"}, 200, {"Content-Type": "application/json"}


async def _change_status(
    db: PostgresqlDB, request_: Request, status: RequestStatus, caller_user_id: int
) -> None:
    """Apply a manual status change if the caller is allowed to make it.

    Raises:
    ------
        Forbidden:
            If the caller may not make this change.
        Conflict:
            If the request's status changed while this change was being checked.
    """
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


@role_authorization(
    RoleName.ADMIN, override=queue_owner_override, override_kwargs={"from_request": True}
)
async def delete(request_id: int, **_kwargs: Any) -> APIResponse:
    """Delete a request and clean up associated handler tasks.

    Returns:
        Tuple of (message, status code, headers).
    """
    db: PostgresqlDB = request.state.db
    rc: RedisClient = request.state.rc

    request_ = await db.get(Request, id=request_id)

    if not request_:
        raise NotFound(f"Request with ID '{request_id}' not found")

    handler_task_hash = hash((request_.queue_id, request_.beatmapset_id)) & 0x7FFFFFFFFFFFFFFF
    handler_task_key = Namespace.QUEUE_REQUEST_HANDLER_TASK.hash_name(handler_task_hash)
    logger.debug(
        f"DELETE /requests/{request_id}: cleaning up handler_task_hash={handler_task_hash}, "
        f"handler_task_key={handler_task_key}, validation_task_hash={hash(('validation', request_.id)) & 0x7FFFFFFFFFFFFFFF}"
    )
    await rc.delete(handler_task_key)

    validation_task_hash = hash(("validation", request_.id)) & 0x7FFFFFFFFFFFFFFF
    validation_task_key = Namespace.QUEUE_REQUEST_HANDLER_TASK.hash_name(validation_task_hash)
    await rc.delete(validation_task_key)

    await db.delete(Request, id=request_id)
    logger.debug(f"DELETE /requests/{request_id}: request deleted from DB")

    return {"message": "Request deleted successfully!"}, 200, {"Content-Type": "application/json"}
