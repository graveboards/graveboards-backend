"""Request status changes against a real database."""

from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.sql import select

from app.database.enums import RequestStatus
from app.database.models import (
    Beatmap,
    Beatmapset,
    BeatmapsetSnapshot,
    BeatmapSnapshot,
    Profile,
    Queue,
    Request,
    RequestStatusEvent,
    User,
)
from app.database.request_status import can_nominate_snapshot, transition_requests
from tests._helpers.data import beatmapset_snapshot_data
from tests._helpers.db import SessionDB

USER_ID = 1015
BEATMAPSET_ID = 10015


def _beatmap_snapshot() -> BeatmapSnapshot:
    return BeatmapSnapshot(
        beatmap_id=100150,
        user_id=USER_ID,
        snapshot_number=1,
        accuracy=5.0,
        ar=5.0,
        beatmapset_id=BEATMAPSET_ID,
        bpm=120.0,
        checksum="a" * 32,
        count_circles=1,
        count_sliders=1,
        count_spinners=0,
        cs=4.0,
        difficulty_rating=2.0,
        drain=5.0,
        failtimes={},
        hit_length=60,
        is_scoreable=True,
        last_updated=datetime(2024, 1, 1, tzinfo=UTC),
        max_combo=10,
        mode="taiko",
        mode_int=1,
        passcount=0,
        playcount=0,
        ranked=0,
        status="pending",
        total_length=60,
        url="https://example.com/beatmaps/100150",
        version="Oni",
    )


async def _seed_request(session: Any) -> Request:
    session.add(User(id=USER_ID))
    await session.flush()
    session.add(Beatmapset(id=BEATMAPSET_ID, user_id=USER_ID))
    queue = Queue(user_id=USER_ID, name="Status queue", description="Test")
    session.add(queue)
    await session.flush()

    snapshot = BeatmapsetSnapshot(
        **{**beatmapset_snapshot_data(BEATMAPSET_ID, "b" * 32, "status"), "user_id": USER_ID}
    )
    session.add(Beatmap(id=100150, beatmapset_id=BEATMAPSET_ID))
    session.add(snapshot)
    await session.flush()

    request = Request(
        user_id=USER_ID, beatmapset_id=BEATMAPSET_ID, queue_id=queue.id, comment="please"
    )
    session.add(request)
    await session.flush()

    return request


@pytest.mark.asyncio
async def test_transition_updates_the_request_and_records_it(db_session: Any) -> None:
    request = await _seed_request(db_session)

    changed = await transition_requests(
        db_session,
        [request.id],
        from_status=RequestStatus.PENDING,
        to_status=RequestStatus.CANCELLED,
        actor_user_id=USER_ID,
    )
    await db_session.flush()
    await db_session.refresh(request)
    events = (await db_session.execute(select(RequestStatusEvent))).scalars().all()

    assert changed == [request.id]
    assert request.status == RequestStatus.CANCELLED
    assert request.status_changed_by_user_id == USER_ID
    assert [(e.request_id, e.from_status, e.to_status, e.actor_user_id) for e in events] == [
        (request.id, RequestStatus.PENDING, RequestStatus.CANCELLED, USER_ID)
    ]


@pytest.mark.asyncio
async def test_transition_records_the_rejection_reason(db_session: Any) -> None:
    request = await _seed_request(db_session)

    changed = await transition_requests(
        db_session,
        [request.id],
        from_status=RequestStatus.PENDING,
        to_status=RequestStatus.REJECTED,
        actor_user_id=None,
        rejection_reason="Already ranked",
    )
    await db_session.flush()
    events = (await db_session.execute(select(RequestStatusEvent))).scalars().all()

    assert changed == [request.id]
    assert [(event.to_status, event.actor_user_id, event.reason) for event in events] == [
        (RequestStatus.REJECTED, None, "Already ranked")
    ]


@pytest.mark.asyncio
async def test_transition_leaves_a_request_that_moved_on(db_session: Any) -> None:
    request = await _seed_request(db_session)

    changed = await transition_requests(
        db_session,
        [request.id],
        from_status=RequestStatus.ACCEPTED,
        to_status=RequestStatus.MODDED,
        actor_user_id=USER_ID,
    )
    await db_session.refresh(request)
    events = (await db_session.execute(select(RequestStatusEvent))).scalars().all()

    assert changed == []
    assert request.status == RequestStatus.PENDING
    assert events == []


@pytest.mark.asyncio
async def test_nominator_check_reads_profile_groups_and_snapshot_modes(db_session: Any) -> None:
    request = await _seed_request(db_session)
    snapshot = await db_session.get(BeatmapsetSnapshot, request.beatmapset_snapshot_id)
    await db_session.refresh(snapshot, ["beatmap_snapshots"])
    snapshot.beatmap_snapshots.append(_beatmap_snapshot())
    profile = Profile(user_id=USER_ID, groups=[{"identifier": "bng", "playmodes": ["taiko"]}])
    db_session.add(profile)
    await db_session.flush()
    db: Any = SessionDB(db_session)

    assert await can_nominate_snapshot(db, USER_ID, request.beatmapset_snapshot_id)

    profile.groups = [{"identifier": "bng", "playmodes": ["mania"]}]
    await db_session.flush()

    assert not await can_nominate_snapshot(db, USER_ID, request.beatmapset_snapshot_id)
