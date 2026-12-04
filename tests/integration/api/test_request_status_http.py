"""Request status changes through the HTTP layer against a real database."""

from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.sql import select

from app.database.enums import RequestStatus
from app.database.models import (
    Beatmapset,
    BeatmapsetSnapshot,
    Queue,
    Request,
    RequestStatusEvent,
    User,
)
from app.security import generate_token
from app.test_app import create_test_app
from tests._helpers.data import beatmapset_snapshot_data
from tests._helpers.db import SessionDB

REQUESTER = 3001
OWNER = 3002
BEATMAPSET = 30001
QUEUE = 3001
REQUEST = 3001


async def _seed(session: Any, *, queue_open: bool = True) -> Request:
    session.add(User(id=REQUESTER))
    session.add(User(id=OWNER))
    session.add(Beatmapset(id=BEATMAPSET, user_id=REQUESTER))
    queue = Queue(
        id=QUEUE,
        user_id=OWNER,
        name="Status queue",
        description="Test",
        visibility=0,
        is_open=queue_open,
    )
    session.add(queue)
    await session.flush()

    snapshot = BeatmapsetSnapshot(
        id=REQUEST,
        **{
            **beatmapset_snapshot_data(BEATMAPSET, "c" * 32, "status"),
            "user_id": REQUESTER,
            "status": "pending",
            "ranked": 0,
        },
    )
    session.add(snapshot)
    await session.flush()

    request = Request(
        id=REQUEST,
        user_id=REQUESTER,
        beatmapset_id=BEATMAPSET,
        queue_id=QUEUE,
        comment="please",
        status=RequestStatus.CANCELLED,
        status_changed_by_user_id=REQUESTER,
    )
    session.add(request)
    await session.flush()

    return request


def _app(db: Any) -> Any:
    app = create_test_app(mock_db=db)

    async def app_with_state(scope: Any, receive: Any, send: Any) -> None:
        scope.setdefault("state", {})
        await app(scope, receive, send)

    return app_with_state


def _headers(user_id: int) -> dict[str, str]:
    return {"Authorization": f"Bearer {generate_token(user_id)}"}


@pytest.mark.asyncio
async def test_reopening_a_request_through_http_updates_it_and_records_the_event(
    db_session: Any, authenticated_user_id: Any
) -> None:
    request = await _seed(db_session)
    app = _app(SessionDB(db_session))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        with authenticated_user_id(REQUESTER):
            before = await client.get(f"/api/v1/requests/{request.id}", headers=_headers(REQUESTER))
            response = await client.patch(
                f"/api/v1/requests/{request.id}",
                params={"from_status": RequestStatus.CANCELLED},
                json={"status": RequestStatus.PENDING},
                headers=_headers(REQUESTER),
            )

    await db_session.refresh(request)
    events = (
        (
            await db_session.execute(
                select(RequestStatusEvent).where(RequestStatusEvent.request_id == request.id)
            )
        )
        .scalars()
        .all()
    )

    assert before.status_code == 200
    assert before.json()["cancelled_by_requester"] is True
    assert "status_changed_by_user_id" not in before.json()
    assert response.status_code == 200
    assert request.status == RequestStatus.PENDING
    assert request.status_changed_by_user_id == REQUESTER
    assert [(event.from_status, event.to_status, event.actor_user_id) for event in events] == [
        (RequestStatus.CANCELLED, RequestStatus.PENDING, REQUESTER)
    ]


@pytest.mark.asyncio
async def test_stale_from_status_is_refused_through_http(
    db_session: Any, authenticated_user_id: Any
) -> None:
    request = await _seed(db_session)
    app = _app(SessionDB(db_session))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        with authenticated_user_id(REQUESTER):
            response = await client.patch(
                f"/api/v1/requests/{request.id}",
                params={"from_status": RequestStatus.PENDING},
                json={"status": RequestStatus.ACCEPTED},
                headers=_headers(REQUESTER),
            )

    await db_session.refresh(request)

    assert response.status_code == 409
    assert request.status == RequestStatus.CANCELLED


@pytest.mark.asyncio
async def test_reopening_on_a_closed_queue_is_refused_through_http(
    db_session: Any, authenticated_user_id: Any
) -> None:
    request = await _seed(db_session, queue_open=False)
    app = _app(SessionDB(db_session))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        with authenticated_user_id(REQUESTER):
            response = await client.patch(
                f"/api/v1/requests/{request.id}",
                params={"from_status": RequestStatus.CANCELLED},
                json={"status": RequestStatus.PENDING},
                headers=_headers(REQUESTER),
            )

    await db_session.refresh(request)

    assert response.status_code == 403
    assert request.status == RequestStatus.CANCELLED
