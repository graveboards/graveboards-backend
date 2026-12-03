"""Submission authorization for private queues."""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import insert

from app.database.crud.r import _R
from app.database.models import ModelClass, Queue, User
from app.security import generate_token
from app.test_app import create_test_app
from tests._helpers.mocks import MockSession

OWNER = 1
OUTSIDER = 2
PRIVATE_QUEUE = 12


class SessionDB:
    """Adapts the transaction-scoped session to the database surface handlers use."""

    def __init__(self, session):
        self._session = session

    def session(self):
        return MockSession(self._session)

    async def get(self, model, **kwargs):
        return await _R._get_instance(ModelClass.from_model(model), self._session, **kwargs)

    async def get_many(self, model, **kwargs):
        return await _R._get_instances(ModelClass.from_model(model), self._session, **kwargs)


@pytest.fixture
async def private_queue_db(db_session):
    await db_session.execute(insert(User).values([{"id": OWNER}, {"id": OUTSIDER}]))
    await db_session.execute(
        insert(Queue).values(
            id=PRIVATE_QUEUE,
            user_id=OWNER,
            name="Private queue",
            description="private",
            visibility=2,
            is_open=True,
        )
    )
    return SessionDB(db_session)


@pytest.mark.asyncio
async def test_submission_to_private_queue_is_hidden(private_queue_db, authenticated_user_id):
    app = create_test_app(mock_db=private_queue_db)

    async def app_with_state(scope, receive, send):
        scope.setdefault("state", {})
        await app(scope, receive, send)

    headers = {"Authorization": f"Bearer {generate_token(OUTSIDER)}"}
    body = {"beatmapset_id": 999, "queue_id": PRIVATE_QUEUE, "comment": "", "mv_checked": False}

    async with AsyncClient(
        transport=ASGITransport(app=app_with_state), base_url="http://test"
    ) as client:
        with authenticated_user_id(OUTSIDER):
            response = await client.post("/api/v1/requests", json=body, headers=headers)

    assert response.status_code == 404
    assert "not found" in response.json()["detail"].lower()
