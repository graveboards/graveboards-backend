"""Regression tests for public filter/sort aliases on JSON-backed fields."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from app.database.crud.r import _R
from app.database.models import (
    Beatmapset,
    BeatmapsetListing,
    BeatmapsetSnapshot,
    ModelClass,
    User,
)


def _snapshot_data(beatmapset_id: int, checksum: str, description: str) -> dict[str, Any]:
    return {
        "beatmapset_id": beatmapset_id,
        "user_id": 12345678,
        "snapshot_number": 1,
        "checksum": checksum,
        "artist": "Artist",
        "artist_unicode": "Artist",
        "availability": {"download_disabled": False, "more_information": None},
        "bpm": 120.0,
        "can_be_hyped": True,
        "creator": "creator",
        "current_nominations": [],
        "description": {"description": description},
        "discussion_enabled": True,
        "discussion_locked": False,
        "favourite_count": 0,
        "is_scoreable": True,
        "last_updated": datetime(2024, 1, 1, tzinfo=UTC),
        "nominations_summary": {
            "current": 0,
            "required": 2,
            "required_meta": {"main_ruleset": 2, "non_main_ruleset": 1},
        },
        "nsfw": False,
        "offset": 0,
        "pack_tags": [],
        "play_count": 0,
        "preview_url": "https://example.com/preview.mp3",
        "ranked": 1,
        "rating": 5.0,
        "ratings": [5],
        "source": "",
        "spotlight": False,
        "status": "ranked",
        "storyboard": False,
        "submitted_date": datetime(2024, 1, 1, tzinfo=UTC),
        "tags": "",
        "title": "Title",
        "title_unicode": "Title",
        "video": False,
    }


async def _seed_snapshots(db_session: Any) -> None:
    db_session.add(User(id=12345678))
    db_session.add_all(
        [
            Beatmapset(id=1001, user_id=12345678),
            Beatmapset(id=1002, user_id=12345678),
        ]
    )
    await db_session.flush()

    db_session.add_all(
        [
            BeatmapsetSnapshot(id=1, **_snapshot_data(1001, "checksum-alpha", "alpha")),
            BeatmapsetSnapshot(id=2, **_snapshot_data(1002, "checksum-beta", "beta")),
        ]
    )
    await db_session.flush()


@pytest.mark.asyncio
async def test_description_filter_executes_against_text(db_session: Any) -> None:
    """The description alias must filter the extracted text, not the JSON column."""
    await _seed_snapshots(db_session)

    stmt = _R._construct_stmt(
        ModelClass.BEATMAPSET_SNAPSHOT,
        _join=(
            BeatmapsetListing,
            BeatmapsetListing.beatmapset_snapshot_id == BeatmapsetSnapshot.id,
        ),
        _filters={"description": {"eq": "alpha"}},
    )

    results = list((await db_session.scalars(stmt)).all())

    assert [result.id for result in results] == [1]


@pytest.mark.asyncio
async def test_description_sorting_executes_against_text(db_session: Any) -> None:
    """The description alias must sort the extracted text, not the JSON column."""
    await _seed_snapshots(db_session)

    stmt = _R._construct_stmt(
        ModelClass.BEATMAPSET_SNAPSHOT,
        _join=(
            BeatmapsetListing,
            BeatmapsetListing.beatmapset_snapshot_id == BeatmapsetSnapshot.id,
        ),
        _sorting=[{"field": "BeatmapsetSnapshot.description", "order": "desc"}],
    )

    results = list((await db_session.scalars(stmt)).all())

    assert [result.id for result in results] == [2, 1]
