"""Regression tests for public filter/sort aliases on JSON-backed fields."""

from __future__ import annotations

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
from tests._helpers.data import beatmapset_snapshot_data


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
            BeatmapsetSnapshot(id=1, **beatmapset_snapshot_data(1001, "checksum-alpha", "alpha")),
            BeatmapsetSnapshot(id=2, **beatmapset_snapshot_data(1002, "checksum-beta", "beta")),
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
        _where=BeatmapsetSnapshot.beatmapset_id.in_([1001, 1002]),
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
        _where=BeatmapsetSnapshot.beatmapset_id.in_([1001, 1002]),
    )

    results = list((await db_session.scalars(stmt)).all())

    assert [result.id for result in results] == [2, 1]
