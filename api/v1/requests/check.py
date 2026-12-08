"""Read-only pre-submission eligibility check across one or more queues."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from connexion import request
from connexion.exceptions import Forbidden
from connexion.problem import problem

from app.beatmaps.preview import (
    OsuPreviewUnavailableError,
    fetch_ephemeral_beatmapset,
    is_beatmapset_archived,
    serialize_beatmapset_preview,
)
from app.database.rules.engine.preflight import check_request_eligibility
from app.security import with_authenticated_user_id

if TYPE_CHECKING:
    from api.http_types import APIResponse
    from app.database import PostgresqlDB
    from app.redis_client import RedisClient

__all__ = ["post"]


@with_authenticated_user_id()
async def post(
    body: dict[str, Any],
    _caller_user_id: int | None = None,
    **_kwargs: Any,
) -> APIResponse:
    """Preview a beatmapset and evaluate queue eligibility without DB or rule-quota mutations."""
    if _caller_user_id is None:
        raise Forbidden("Authenticated user could not be determined")

    rc: RedisClient = request.state.rc
    db: PostgresqlDB = request.state.db

    beatmapset_id = int(body["beatmapset_id"])
    queue_ids = [int(qid) for qid in body["queue_ids"]]

    try:
        beatmapset_dict = await fetch_ephemeral_beatmapset(
            beatmapset_id,
            rc,
            caller_user_id=_caller_user_id,
            db=db,
        )
    except OsuPreviewUnavailableError as exc:
        return (
            problem(
                status=502,
                title="Bad Gateway",
                detail=str(exc),
                type="about:blank",
            ),
            502,
            {"Content-Type": "application/problem+json"},
        )

    archived = await is_beatmapset_archived(db, beatmapset_id)
    preview_payload = serialize_beatmapset_preview(beatmapset_dict, is_archived=archived)
    eligibility = await check_request_eligibility(
        beatmapset_dict,
        queue_ids,
        caller_user_id=_caller_user_id,
        db=db,
        rc=rc,
    )

    return (
        {
            "beatmapset": preview_payload,
            **eligibility,
        },
        200,
        {"Content-Type": "application/json"},
    )
