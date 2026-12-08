"""Ephemeral beatmapset preview lookup backed by Redis and the osu! API."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
from authlib.integrations.base_client.errors import OAuthError
from pydantic_core import ValidationError

from app.config import CONFIG, Env
from app.database.models import Beatmapset, BeatmapsetSnapshot
from app.database.rules.context import parse_osu_beatmapset
from app.database.schemas import BeatmapsetSnapshotSchema
from app.exceptions import BadGateway, NotFound, RateLimitExceededError, TooManyRequests
from app.observability.logging import get_logger
from app.osu_api import OsuAPIClient
from app.redis_client import (
    BEATMAPSET_PREVIEW_NOT_FOUND_EXPIRY,
    BEATMAPSET_PREVIEW_RATE_LIMIT_MAX,
    BEATMAPSET_PREVIEW_RATE_LIMIT_WINDOW,
    Namespace,
    enforce_window,
)
from app.redis_client.models import Beatmapset as CachedBeatmapset

if TYPE_CHECKING:
    from app.database import PostgresqlDB
    from app.redis_client import RedisClient

logger = get_logger(__name__)

__all__ = [
    "fetch_ephemeral_beatmapset",
    "is_beatmapset_archived",
    "load_beatmapset_preview",
    "serialize_beatmapset_preview",
]


def _has_osu_oauth_credentials() -> bool:
    oauth = CONFIG.OAUTH_CONFIGURATION
    return bool(oauth.get("client_id") and oauth.get("client_secret"))


async def _enforce_preview_rate_limit(rc: RedisClient, caller_user_id: int) -> None:
    await enforce_window(
        rc,
        namespace=Namespace.BEATMAPSET_PREVIEW_RATE_LIMIT.value,
        identity=str(caller_user_id),
        max_requests=BEATMAPSET_PREVIEW_RATE_LIMIT_MAX,
        window=BEATMAPSET_PREVIEW_RATE_LIMIT_WINDOW,
        endpoint="beatmapset_preview",
    )


async def _fallback_from_db_snapshot(
    db: PostgresqlDB,
    beatmapset_id: int,
) -> dict[str, Any] | None:
    """Dev-only read-only fallback when osu! OAuth credentials are not configured."""
    snapshot = await db.get(
        BeatmapsetSnapshot,
        beatmapset_id=beatmapset_id,
        _sorting=[{"field": "BeatmapsetSnapshot.snapshot_number", "order": "desc"}],
        _include={"beatmap_snapshots": True, "user_profile": True},
    )
    if not snapshot:
        return None

    dumped = BeatmapsetSnapshotSchema.model_validate(snapshot).model_dump(mode="json")
    dumped["id"] = dumped["beatmapset_id"]
    dumped["beatmaps"] = [
        {**bm, "id": bm["beatmap_id"]} for bm in dumped.get("beatmap_snapshots") or []
    ]
    if dumped.get("user_profile"):
        dumped["user"] = {
            "id": dumped["user_profile"]["user_id"],
            "username": dumped["user_profile"]["username"],
            "avatar_url": dumped["user_profile"]["avatar_url"],
        }
    return dumped


async def is_beatmapset_archived(db: PostgresqlDB | None, beatmapset_id: int) -> bool:
    """Return whether Graveboards already holds an archived record for this beatmapset."""
    if db is None:
        return False
    return await db.get(Beatmapset, id=beatmapset_id) is not None


async def _get_cached_beatmapset(rc: RedisClient, beatmapset_id: int) -> dict[str, Any] | None:
    """Return a cached osu! beatmapset directly from Redis without invoking OsuAPIClient."""
    cached_key = Namespace.CACHED_BEATMAPSET.hash_name(beatmapset_id)
    serialized = await rc.hgetall(cached_key)
    if not serialized:
        return None
    try:
        cached = CachedBeatmapset.deserialize(serialized)
    except (ValidationError, ValueError) as exc:
        logger.warning(
            "Error deserializing cached beatmapset %s from Redis: %s",
            beatmapset_id,
            exc,
        )
        return None
    result: dict[str, Any] = cached.model_dump(mode="json")
    return result


async def fetch_ephemeral_beatmapset(
    beatmapset_id: int,
    rc: RedisClient,
    *,
    caller_user_id: int,
    db: PostgresqlDB | None = None,
) -> dict[str, Any]:
    """Fetch beatmapset metadata from Redis/osu! without writing to PostgreSQL.

    Raises:
        NotFound: Beatmapset does not exist on osu!.
        TooManyRequests: Caller or osu! rate limit exceeded.
        BadGateway: osu! API could not be reached or returned an error.
    """
    not_found_key = Namespace.BEATMAPSET_PREVIEW_NOT_FOUND.hash_name(beatmapset_id)
    if await rc.exists(not_found_key):
        raise NotFound(f"Beatmapset '{beatmapset_id}' was not found on osu!")

    if cached := await _get_cached_beatmapset(rc, beatmapset_id):
        return cached

    await _enforce_preview_rate_limit(rc, caller_user_id)

    if CONFIG.ENV == Env.DEV and not _has_osu_oauth_credentials() and db is not None:
        fallback = await _fallback_from_db_snapshot(db, beatmapset_id)
        if fallback is not None:
            return fallback
        raise NotFound(f"Beatmapset '{beatmapset_id}' was not found")

    try:
        async with OsuAPIClient(rc) as oac:
            beatmapset_data: dict[str, Any] = await oac.get_beatmapset(beatmapset_id)
            return beatmapset_data
    except RateLimitExceededError:
        raise TooManyRequests(
            detail="osu! API rate limit reached. Please try again shortly.",
        ) from None
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code
        if status_code == 404:
            await rc.set(not_found_key, "1", ex=BEATMAPSET_PREVIEW_NOT_FOUND_EXPIRY)
            raise NotFound(f"Beatmapset '{beatmapset_id}' was not found on osu!") from None
        if status_code == 429:
            raise TooManyRequests(
                detail="osu! API rate limit reached. Please try again shortly.",
            ) from None

        logger.warning(
            "osu! API returned HTTP %s when previewing beatmapset %s",
            status_code,
            beatmapset_id,
        )
        raise BadGateway("Could not fetch beatmapset from osu! right now.") from None
    except httpx.HTTPError, OAuthError, TimeoutError:
        logger.warning("Upstream error while previewing beatmapset %s from osu!", beatmapset_id)
        raise BadGateway("Could not reach osu! right now.") from None


def serialize_beatmapset_preview(
    beatmapset_dict: dict[str, Any],
    *,
    is_archived: bool,
) -> dict[str, Any]:
    """Normalize an osu! beatmapset dict into the preview API response shape."""
    bs, beatmaps = parse_osu_beatmapset(beatmapset_dict)

    user_dict = bs.user if isinstance(bs.user, dict) else {}
    avatar_url = user_dict.get("avatar_url") or f"https://a.ppy.sh/{bs.user_id}"
    username = user_dict.get("username") or bs.creator

    return {
        "beatmapset_id": bs.id,
        "snapshot_number": 0,
        "is_archived": is_archived,
        "artist": bs.artist,
        "artist_unicode": bs.artist_unicode,
        "title": bs.title,
        "title_unicode": bs.title_unicode,
        "creator": bs.creator,
        "user_id": bs.user_id,
        "user_profile": {
            "user_id": bs.user_id,
            "username": username,
            "avatar_url": avatar_url,
        },
        "covers": bs.covers.model_dump(mode="json"),
        "status": bs.status,
        "ranked": bs.ranked,
        "bpm": bs.bpm,
        "genre": bs.genre.model_dump(mode="json") if bs.genre else None,
        "language": bs.language.model_dump(mode="json") if bs.language else None,
        "play_count": bs.play_count,
        "favourite_count": bs.favourite_count,
        "source": bs.source,
        "submitted_date": bs.submitted_date.isoformat(),
        "last_updated": bs.last_updated.isoformat(),
        "ranked_date": bs.ranked_date.isoformat() if bs.ranked_date else None,
        "preview_url": bs.preview_url,
        "video": bs.video,
        "storyboard": bs.storyboard,
        "tags": bs.tags,
        "track_id": bs.track_id,
        "beatmap_snapshots": [
            {
                "beatmap_id": bm.id,
                "beatmapset_id": bm.beatmapset_id,
                "snapshot_number": 0,
                "mode": bm.mode,
                "version": bm.version,
                "difficulty_rating": bm.difficulty_rating,
                "total_length": bm.total_length,
                "hit_length": bm.hit_length,
                "bpm": bm.bpm,
                "ar": bm.ar,
                "cs": bm.cs,
                "accuracy": bm.accuracy,
                "drain": bm.drain,
                "url": bm.url,
            }
            for bm in beatmaps
        ],
    }


async def load_beatmapset_preview(
    beatmapset_id: int,
    rc: RedisClient,
    db: PostgresqlDB | None,
    *,
    caller_user_id: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Fetch an ephemeral beatmapset and normalize it into the preview payload.

    Returns the raw beatmapset dict alongside the API payload so callers that also
    evaluate rules do not parse the same response twice.
    """
    beatmapset_dict = await fetch_ephemeral_beatmapset(
        beatmapset_id,
        rc,
        caller_user_id=caller_user_id,
        db=db,
    )
    archived = await is_beatmapset_archived(db, beatmapset_id)
    payload = serialize_beatmapset_preview(beatmapset_dict, is_archived=archived)
    return beatmapset_dict, payload
