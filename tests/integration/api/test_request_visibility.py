"""Queue visibility enforcement for request listings and search."""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import insert

from app.database.crud.r import _R
from app.database.models import (
    Beatmapset,
    BeatmapsetSnapshot,
    ModelClass,
    Queue,
    QueueRule,
    Request,
    Role,
    User,
    queue_manager_association,
    user_role_association,
)
from app.database.queue_access import request_visibility_where
from app.security import generate_token
from app.test_app import create_test_app
from tests._helpers.data import full_beatmapset_dict
from tests._helpers.mocks import MockSession

OWNER = 1
OUTSIDER = 2
MANAGER = 3
ADMIN = 4
SUBMITTER = 5

PUBLIC_QUEUE = 10
UNLISTED_QUEUE = 11
PRIVATE_QUEUE = 12
MANAGED_PRIVATE_QUEUE = 13

PUBLIC_REQUEST = 20
UNLISTED_REQUEST = 21
PRIVATE_REQUEST = 22
MANAGED_PRIVATE_REQUEST = 23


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


async def _seed(session) -> None:
    await session.execute(
        insert(User).values(
            [{"id": user_id} for user_id in (OWNER, OUTSIDER, MANAGER, ADMIN, SUBMITTER)]
        )
    )
    await session.execute(insert(Role).values([{"id": 1, "name": "admin"}]))
    await session.execute(insert(user_role_association).values([{"user_id": ADMIN, "role_id": 1}]))
    await session.execute(
        insert(Queue).values(
            [
                {
                    "id": PUBLIC_QUEUE,
                    "user_id": OWNER,
                    "name": "Public queue",
                    "description": "public",
                    "visibility": 0,
                    "is_open": True,
                },
                {
                    "id": UNLISTED_QUEUE,
                    "user_id": OWNER,
                    "name": "Unlisted queue",
                    "description": "unlisted",
                    "visibility": 1,
                    "is_open": True,
                },
                {
                    "id": PRIVATE_QUEUE,
                    "user_id": OWNER,
                    "name": "Private queue",
                    "description": "private",
                    "visibility": 2,
                    "is_open": True,
                },
                {
                    "id": MANAGED_PRIVATE_QUEUE,
                    "user_id": MANAGER,
                    "name": "Managed private queue",
                    "description": "managed private",
                    "visibility": 2,
                    "is_open": True,
                },
            ]
        )
    )
    await session.execute(
        insert(queue_manager_association).values([{"queue_id": PRIVATE_QUEUE, "user_id": MANAGER}])
    )
    await session.execute(
        insert(QueueRule).values(
            [
                {
                    "id": 1,
                    "queue_id": PUBLIC_QUEUE,
                    "type": "rate_limit",
                    "config": {"max_requests": 1, "period": "day", "scope": "user"},
                    "is_public": True,
                },
                {
                    "id": 2,
                    "queue_id": PUBLIC_QUEUE,
                    "type": "blacklist",
                    "config": {"targets": [1]},
                    "is_public": False,
                },
                {
                    "id": 3,
                    "queue_id": PRIVATE_QUEUE,
                    "type": "rate_limit",
                    "config": {"max_requests": 1, "period": "day", "scope": "user"},
                    "is_public": True,
                },
            ]
        )
    )

    for set_id, queue_id in (
        (PUBLIC_REQUEST, PUBLIC_QUEUE),
        (UNLISTED_REQUEST, UNLISTED_QUEUE),
        (PRIVATE_REQUEST, PRIVATE_QUEUE),
        (MANAGED_PRIVATE_REQUEST, MANAGED_PRIVATE_QUEUE),
    ):
        await session.execute(insert(Beatmapset).values(id=set_id, user_id=SUBMITTER))
        snapshot = full_beatmapset_dict(
            id=set_id,
            beatmapset_id=set_id,
            user_id=SUBMITTER,
            snapshot_number=1,
            checksum=str(set_id).zfill(32),
        )
        await session.execute(
            insert(BeatmapsetSnapshot.__table__).values(
                **{
                    key: value
                    for key, value in snapshot.items()
                    if key in BeatmapsetSnapshot.__table__.columns
                }
            )
        )
        await session.execute(
            insert(Request).values(
                id=set_id,
                user_id=SUBMITTER,
                beatmapset_id=set_id,
                beatmapset_snapshot_id=set_id,
                queue_id=queue_id,
                comment="",
                mv_checked=False,
            )
        )


@pytest.fixture
async def visibility_db(db_session):
    await _seed(db_session)
    return SessionDB(db_session)


async def _request_ids(db, caller_user_id: int | None, queue_id: int | None = None) -> list[int]:
    where = await request_visibility_where(db, caller_user_id, queue_id=queue_id)
    rows = await db.get_many(Request, _where=where)
    return [row.id for row in rows]


def _app(db):
    app = create_test_app(mock_db=db)

    async def app_with_state(scope, receive, send):
        scope.setdefault("state", {})
        await app(scope, receive, send)

    return app_with_state


@pytest.mark.asyncio
async def test_listing_policy_excludes_unlisted_and_private(visibility_db):
    assert await _request_ids(visibility_db, OUTSIDER) == [PUBLIC_REQUEST]
    assert await _request_ids(visibility_db, OWNER) == [
        PUBLIC_REQUEST,
        UNLISTED_REQUEST,
        PRIVATE_REQUEST,
    ]
    assert await _request_ids(visibility_db, MANAGER) == [
        PUBLIC_REQUEST,
        PRIVATE_REQUEST,
        MANAGED_PRIVATE_REQUEST,
    ]
    assert await _request_ids(visibility_db, SUBMITTER) == [
        PUBLIC_REQUEST,
        UNLISTED_REQUEST,
        PRIVATE_REQUEST,
        MANAGED_PRIVATE_REQUEST,
    ]
    assert await _request_ids(visibility_db, ADMIN) == [
        PUBLIC_REQUEST,
        UNLISTED_REQUEST,
        PRIVATE_REQUEST,
        MANAGED_PRIVATE_REQUEST,
    ]


@pytest.mark.asyncio
async def test_pinned_queue_is_a_direct_fetch(visibility_db):
    assert await _request_ids(visibility_db, OUTSIDER, queue_id=UNLISTED_QUEUE) == [
        UNLISTED_REQUEST
    ]


@pytest.mark.asyncio
async def test_pinned_private_queue_requires_ownership_or_management(visibility_db):
    assert await _request_ids(visibility_db, OUTSIDER, queue_id=PRIVATE_QUEUE) == []
    assert await _request_ids(visibility_db, OWNER, queue_id=PRIVATE_QUEUE) == [PRIVATE_REQUEST]
    assert await _request_ids(visibility_db, MANAGER, queue_id=PRIVATE_QUEUE) == [PRIVATE_REQUEST]
    assert await _request_ids(visibility_db, SUBMITTER, queue_id=PRIVATE_QUEUE) == [PRIVATE_REQUEST]
    assert await _request_ids(visibility_db, ADMIN, queue_id=PRIVATE_QUEUE) == [PRIVATE_REQUEST]


@pytest.mark.asyncio
async def test_pinned_missing_queue_matches_nothing(visibility_db):
    assert await _request_ids(visibility_db, ADMIN, queue_id=999) == []


@pytest.mark.asyncio
async def test_private_queue_requests_are_not_exposed_through_http(
    visibility_db, authenticated_user_id
):
    app = _app(visibility_db)
    outsider_headers = {"Authorization": f"Bearer {generate_token(OUTSIDER)}"}
    owner_headers = {"Authorization": f"Bearer {generate_token(OWNER)}"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        with authenticated_user_id(OUTSIDER):
            by_param = await client.get(
                "/api/v1/requests",
                params={"queue_id": PRIVATE_QUEUE, "include[queue]": "true"},
                headers=outsider_headers,
            )
            by_filter = await client.get(
                "/api/v1/requests",
                params={"filters[queue_id][eq]": str(PRIVATE_QUEUE), "include[queue]": "true"},
                headers=outsider_headers,
            )
            unscoped = await client.get("/api/v1/requests", headers=outsider_headers)
            unlisted = await client.get(
                "/api/v1/requests", params={"queue_id": UNLISTED_QUEUE}, headers=outsider_headers
            )
            grouped = await client.get(
                "/api/v1/requests",
                params={"filters[queue_id][eq]": str(PRIVATE_QUEUE), "group_by": "status"},
                headers=outsider_headers,
            )

        with authenticated_user_id(OWNER):
            owner_view = await client.get(
                "/api/v1/requests",
                params={"queue_id": PRIVATE_QUEUE, "include[queue]": "true"},
                headers=owner_headers,
            )

    assert by_param.status_code == 200
    assert by_param.json() == []
    assert by_filter.status_code == 200
    assert by_filter.json() == []
    assert [row["id"] for row in unscoped.json()] == [PUBLIC_REQUEST]
    assert [row["id"] for row in unlisted.json()] == [UNLISTED_REQUEST]
    assert grouped.status_code == 200
    assert grouped.json()["total_items"] == 0
    assert grouped.json()["total_groups"] == 0
    assert grouped.json()["groups"] == []
    assert [row["id"] for row in owner_view.json()] == [PRIVATE_REQUEST]
    assert owner_view.json()[0]["queue"]["name"] == "Private queue"


@pytest.mark.asyncio
async def test_private_queue_get_is_not_found_for_outsiders(visibility_db, authenticated_user_id):
    app = _app(visibility_db)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:

        async def get_as(user_id: int, path: str):
            with authenticated_user_id(user_id):
                return await client.get(
                    path, headers={"Authorization": f"Bearer {generate_token(user_id)}"}
                )

        assert (await get_as(OUTSIDER, f"/api/v1/queues/{PRIVATE_QUEUE}")).status_code == 404
        assert (await get_as(OWNER, f"/api/v1/queues/{PRIVATE_QUEUE}")).status_code == 200
        assert (await get_as(ADMIN, f"/api/v1/queues/{PRIVATE_QUEUE}")).status_code == 200
        assert (await get_as(OUTSIDER, f"/api/v1/queues/{UNLISTED_QUEUE}")).status_code == 200


@pytest.mark.asyncio
async def test_request_get_follows_queue_visibility(visibility_db, authenticated_user_id):
    app = _app(visibility_db)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:

        async def get_as(user_id: int, request_id: int):
            with authenticated_user_id(user_id):
                return await client.get(
                    f"/api/v1/requests/{request_id}",
                    headers={"Authorization": f"Bearer {generate_token(user_id)}"},
                )

        assert (await get_as(OUTSIDER, PUBLIC_REQUEST)).status_code == 200
        assert (await get_as(OUTSIDER, UNLISTED_REQUEST)).status_code == 200
        assert (await get_as(OUTSIDER, PRIVATE_REQUEST)).status_code == 404
        assert (await get_as(OUTSIDER, 999999)).status_code == 404
        assert (await get_as(OWNER, PRIVATE_REQUEST)).status_code == 200
        assert (await get_as(MANAGER, PRIVATE_REQUEST)).status_code == 200
        assert (await get_as(SUBMITTER, PRIVATE_REQUEST)).status_code == 200
        assert (await get_as(ADMIN, PRIVATE_REQUEST)).status_code == 200


@pytest.mark.asyncio
async def test_my_requests_keeps_own_private_submissions(visibility_db, authenticated_user_id):
    app = _app(visibility_db)
    headers = {"Authorization": f"Bearer {generate_token(SUBMITTER)}"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        with authenticated_user_id(SUBMITTER):
            response = await client.get(
                "/api/v1/requests",
                params={"filters[user_id][eq]": str(SUBMITTER)},
                headers=headers,
            )

    assert response.status_code == 200
    assert [row["id"] for row in response.json()] == [
        PUBLIC_REQUEST,
        UNLISTED_REQUEST,
        PRIVATE_REQUEST,
        MANAGED_PRIVATE_REQUEST,
    ]


@pytest.mark.asyncio
async def test_request_search_applies_queue_visibility(visibility_db):
    app = _app(visibility_db)
    headers = {"Authorization": f"Bearer {generate_token(OUTSIDER)}"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(
            "/api/v1/search",
            params={"q": '{"scope": "requests"}'},
            headers=headers,
        )

    assert response.status_code == 200
    assert [row["id"] for row in response.json()] == [PUBLIC_REQUEST]


@pytest.mark.asyncio
async def test_queue_includes_expose_only_public_rules(visibility_db, authenticated_user_id):
    app = _app(visibility_db)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        with authenticated_user_id(OUTSIDER):
            response = await client.get(
                f"/api/v1/queues/{PUBLIC_QUEUE}",
                params={"include[rules]": "true"},
                headers={"Authorization": f"Bearer {generate_token(OUTSIDER)}"},
            )

    assert response.status_code == 200
    assert [rule["id"] for rule in response.json()["rules"]] == [1]


@pytest.mark.asyncio
async def test_queue_search_exposes_only_public_rules(visibility_db, authenticated_user_id):
    app = _app(visibility_db)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        with authenticated_user_id(OUTSIDER):
            response = await client.get(
                "/api/v1/search",
                params={"q": '{"scope": "queues"}', "include[rules]": "true"},
                headers={"Authorization": f"Bearer {generate_token(OUTSIDER)}"},
            )

    assert response.status_code == 200
    assert [queue["id"] for queue in response.json()] == [PUBLIC_QUEUE]
    assert [rule["id"] for rule in response.json()[0]["rules"]] == [1]


@pytest.mark.asyncio
async def test_request_queue_includes_expose_only_public_rules(
    visibility_db, authenticated_user_id
):
    app = _app(visibility_db)
    headers = {"Authorization": f"Bearer {generate_token(OUTSIDER)}"}
    include = {"include[queue][rules]": "true"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        with authenticated_user_id(OUTSIDER):
            listing = await client.get(
                "/api/v1/requests",
                params={**include, "filters[queue_id][eq]": str(PUBLIC_QUEUE)},
                headers=headers,
            )
            single = await client.get(
                f"/api/v1/requests/{PUBLIC_REQUEST}", params=include, headers=headers
            )
            search = await client.get(
                "/api/v1/search",
                params={"q": '{"scope": "requests"}', **include},
                headers=headers,
            )

    assert [rule["id"] for rule in listing.json()[0]["queue"]["rules"]] == [1]
    assert [rule["id"] for rule in single.json()["queue"]["rules"]] == [1]
    assert [rule["id"] for rule in search.json()[0]["queue"]["rules"]] == [1]
