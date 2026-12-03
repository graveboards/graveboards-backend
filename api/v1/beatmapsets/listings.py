"""Listing-related endpoints for beatmapsets."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from connexion import request

from api.decorators import api_query
from api.grouping import grouped_response
from api.utils import build_pydantic_include
from app.database.models import BeatmapsetListing, BeatmapsetSnapshot, ModelClass

if TYPE_CHECKING:
    from api.http_types import APIResponse
    from app.database import PostgresqlDB
from app.database.schemas import BeatmapsetSnapshotSchema
from app.spec import get_include_schema

__all__ = ["search"]


@api_query(ModelClass.BEATMAPSET_SNAPSHOT, many=True)
async def search(**kwargs: Any) -> APIResponse:
    """Search for beatmapset snapshots in listings.

    Returns:
        Tuple of (snapshots data, status code, headers).
    """
    db: PostgresqlDB = request.state.db

    grouped = await grouped_response(
        db,
        BeatmapsetSnapshot,
        BeatmapsetSnapshotSchema,
        kwargs,
        join=(BeatmapsetListing, BeatmapsetListing.beatmapset_snapshot_id == BeatmapsetSnapshot.id),
    )
    if grouped is not None:
        return grouped

    beatmapset_snapshots = await db.get_many(
        BeatmapsetSnapshot,
        _join=(
            BeatmapsetListing,
            BeatmapsetListing.beatmapset_snapshot_id == BeatmapsetSnapshot.id,
        ),
        **kwargs,
    )

    if not beatmapset_snapshots:
        return [], 200, {"Content-Type": "application/json"}

    include = build_pydantic_include(
        obj=beatmapset_snapshots[0],
        include_schema=get_include_schema(ModelClass.BEATMAPSET_SNAPSHOT),
        request_include=kwargs.get("_include"),
    )

    beatmapset_snapshots_data = [
        BeatmapsetSnapshotSchema.model_validate(beatmapset_snapshot).model_dump(include=include)
        for beatmapset_snapshot in beatmapset_snapshots
    ]

    return beatmapset_snapshots_data, 200, {"Content-Type": "application/json"}
