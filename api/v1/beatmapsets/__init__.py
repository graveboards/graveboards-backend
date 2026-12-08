"""Re-exports for the beatmapsets v1 API."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
from connexion import request
from connexion.problem import problem

from api.decorators import api_query
from api.grouping import grouped_response
from api.utils import build_pydantic_include
from app.database.enums import RoleName
from app.database.models import Beatmapset, ModelClass
from app.database.schemas import BeatmapsetSchema
from app.exceptions import NotFound

if TYPE_CHECKING:
    from api.http_types import APIResponse
    from app.database import PostgresqlDB
    from app.redis_client import RedisClient
from app.security import role_authorization
from app.spec import get_include_schema

from . import listings, preview, snapshots, tags

__all__ = ["get", "listings", "post", "preview", "search", "snapshots", "tags"]


@api_query(ModelClass.BEATMAPSET, many=True)
async def search(**kwargs: Any) -> APIResponse:
    """Search for beatmapsets.

    Returns:
        Tuple of (beatmapsets data, status code, headers).
    """
    db: PostgresqlDB = request.state.db

    grouped = await grouped_response(db, Beatmapset, BeatmapsetSchema, kwargs)
    if grouped is not None:
        return grouped

    beatmapsets = await db.get_many(Beatmapset, **kwargs)

    if not beatmapsets:
        return [], 200, {"Content-Type": "application/json"}

    include = build_pydantic_include(
        obj=beatmapsets[0],
        include_schema=get_include_schema(ModelClass.BEATMAPSET),
        request_include=kwargs.get("_include"),
    )

    beatmapsets_data = [
        BeatmapsetSchema.model_validate(beatmapset).model_dump(include=include)
        for beatmapset in beatmapsets
    ]

    return beatmapsets_data, 200, {"Content-Type": "application/json"}


@api_query(ModelClass.BEATMAPSET)
async def get(beatmapset_id: int, **kwargs: Any) -> APIResponse:
    """Get a single beatmapset by ID.

    Returns:
        Tuple of (beatmapset data, status code, headers).
    """
    db: PostgresqlDB = request.state.db

    beatmapset = await db.get(Beatmapset, id=beatmapset_id, **kwargs)

    if not beatmapset:
        raise NotFound(f"Beatmapset with beatmapset_id '{beatmapset_id}' not found")

    include = build_pydantic_include(
        obj=beatmapset,
        include_schema=get_include_schema(ModelClass.BEATMAPSET),
        request_include=kwargs.get("_include"),
    )

    beatmapset_data = BeatmapsetSchema.model_validate(beatmapset).model_dump(include=include)

    return beatmapset_data, 200, {"Content-Type": "application/json"}


@api_query(ModelClass.BEATMAPSET)
@role_authorization(RoleName.ADMIN)
async def post(
    body: dict[str, Any],
    rc: RedisClient | None = None,
    db: PostgresqlDB | None = None,
    bm: Any = None,
    **_kwargs: Any,
) -> APIResponse:
    """Create or update a beatmapset from the osu! API.

    Returns:
        Tuple of (changelog message, status code, headers).
    """
    if rc is None:
        rc = request.state.rc
    if db is None:
        db = request.state.db

    beatmapset_id = body["id"]

    try:
        if bm is None:
            from app.beatmaps import BeatmapManager as _BeatmapManager

            bm = _BeatmapManager(rc, db)
        changelog = await bm.archive(beatmapset_id)
    except httpx.HTTPStatusError as e:
        return (
            problem(
                status=e.response.status_code,
                title="osu! API Error",
                detail=e.response.text[:500],
                type="about:blank",
            ),
            e.response.status_code,
            {"Content-Type": "application/problem+json"},
        )

    if changelog.get("snapshotted_beatmapset") or changelog.get("snapshotted_beatmaps"):
        num_snapshotted_beatmaps = len(changelog.get("snapshotted_beatmaps", []))
        changelog["message"] = f"Snapshotted {num_snapshotted_beatmaps} beatmap(s)"
        if "updated_beatmapset" in changelog:
            del changelog["updated_beatmapset"]
        if "updated_beatmaps" in changelog:
            del changelog["updated_beatmaps"]
        status_code = 201
    elif changelog.get("updated_beatmapset") or changelog.get("updated_beatmaps"):
        num_beatmaps = len(changelog.get("updated_beatmaps", []))
        num_beatmapset_fields = (
            len(changelog.get("updated_beatmapset", {})) - 1
            if changelog.get("updated_beatmapset")
            else 0
        )
        num_beatmap_fields = (
            sum(len(fields) for fields in changelog.get("updated_beatmaps", [])) - num_beatmaps
            if num_beatmaps
            else 0
        )
        changelog["message"] = (
            f"Updated {num_beatmapset_fields} field(s) in the beatmapset "
            f"and {num_beatmap_fields} field(s) "
            f"in {num_beatmaps} beatmap(s)"
        )
        if "snapshotted_beatmapset" in changelog:
            del changelog["snapshotted_beatmapset"]
        if "snapshotted_beatmaps" in changelog:
            del changelog["snapshotted_beatmaps"]
        status_code = 200
    else:
        changelog["message"] = "The beatmapset and its beatmaps are fully up-to-date"
        if "snapshotted_beatmapset" in changelog:
            del changelog["snapshotted_beatmapset"]
        if "snapshotted_beatmaps" in changelog:
            del changelog["snapshotted_beatmaps"]
        status_code = 200

    return changelog, status_code, {"Content-Type": "application/json"}
