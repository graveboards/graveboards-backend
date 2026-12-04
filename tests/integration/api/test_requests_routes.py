"""
Integration tests for POST /api/v1/requests endpoint.

Tests the beatmapset request submission via full HTTP stack.
"""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests._helpers.data import full_beatmapset_dict
from tests._helpers.mocks import MockLockCtx, MockSession


def _status_change_session(changed: list[int]) -> MagicMock:
    """A session whose status update reports ``changed`` as the updated request IDs."""
    result = MagicMock()
    result.scalars.return_value.all.return_value = changed
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    return session


class TestRequestsPostIntegration:
    """Integration tests for POST /api/v1/requests endpoint."""

    TEST_USER_ID = 12345678
    TEST_BEATMAPSET_ID = 35965
    TEST_QUEUE_ID = 1

    @pytest.fixture
    def mock_rc(self) -> AsyncMock:
        """Create a mock Redis client."""
        from unittest.mock import AsyncMock

        mock_rc = AsyncMock()
        mock_rc.hgetall = AsyncMock(return_value=None)
        mock_rc.getdel = AsyncMock(return_value=None)
        mock_rc.hset = AsyncMock(return_value=True)
        mock_rc.expire = AsyncMock(return_value=True)
        return mock_rc

    @pytest.fixture
    def valid_request_body(self) -> dict[str, Any]:
        """Return a valid request submission body."""
        return {
            "user_id": self.TEST_USER_ID,
            "beatmapset_id": self.TEST_BEATMAPSET_ID,
            "queue_id": self.TEST_QUEUE_ID,
            "comment": "Please rank this beatmapset!",
            "mv_checked": False,
        }

    @pytest.fixture
    def mock_osu_client(self, mock_rc: AsyncMock) -> MagicMock:
        """Create a mock osu client."""
        mock_client = MagicMock()
        mock_client.rc = mock_rc
        return mock_client

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_success_submits_request_and_queues_task(
        self,
        test_client_with_mocks: Any,
        valid_request_body: dict[str, Any],
        mock_osu_client: MagicMock,
        security_disabled: Any,
        authenticated_user_id: Any,
    ) -> None:
        """Test successful request submission that queues task for processing."""
        from app.redis_client.models import QueueRequestHandlerTask

        mock_queue = MagicMock()
        mock_queue.id = self.TEST_QUEUE_ID
        mock_queue.name = "test_queue"
        mock_queue.is_open = True

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []

        mock_sess = AsyncMock()
        mock_sess.execute = AsyncMock(return_value=mock_result)

        mock_db = AsyncMock()
        mock_db.get.side_effect = [
            mock_queue,
            None,
            None,
        ]
        mock_db.add = AsyncMock()
        mock_db.session = MockSession(session=mock_sess)

        mock_rc = AsyncMock()
        mock_rc.incr = AsyncMock(return_value=1)
        mock_rc.expire = AsyncMock(return_value=True)
        mock_rc.exists = AsyncMock(return_value=False)
        mock_rc.hset = AsyncMock(return_value=True)
        mock_rc.publish = AsyncMock(return_value=True)
        mock_rc.hgetall = AsyncMock(return_value=None)

        mock_rc.lock_ctx = MagicMock(return_value=MockLockCtx())

        async def mock_get_beatmapset_wip(*args: Any, **kwargs: Any) -> dict[str, Any]:
            beatmapset = full_beatmapset_dict()
            beatmapset["id"] = self.TEST_BEATMAPSET_ID
            return beatmapset

        mock_osu_client.get_beatmapset = AsyncMock(side_effect=mock_get_beatmapset_wip)
        mock_osu_client.__aenter__ = AsyncMock(return_value=mock_osu_client)
        mock_osu_client.__aexit__ = AsyncMock(return_value=False)

        test_client = test_client_with_mocks(mock_rc=mock_rc, mock_db=mock_db)

        with authenticated_user_id(self.TEST_USER_ID):
            with patch("api.v1.requests.OsuAPIClient", return_value=mock_osu_client):
                response = test_client.post("/api/v1/requests", json=valid_request_body)

        assert response.status_code == 202
        data = response.json()
        assert "message" in data
        assert data["message"] == "Request submitted and queued for processing!"
        assert "task_id" in data
        assert data["task_id"] is not None

        expected_task = QueueRequestHandlerTask(
            user_id=self.TEST_USER_ID,
            beatmapset_id=self.TEST_BEATMAPSET_ID,
            queue_id=self.TEST_QUEUE_ID,
            comment=valid_request_body["comment"],
            mv_checked=valid_request_body["mv_checked"],
            http_request_id="",
        )
        assert int(data["task_id"]) == expected_task.hashed_id

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_queue_not_found(
        self,
        test_client_with_mocks: Any,
        valid_request_body: dict[str, Any],
        security_disabled: Any,
        authenticated_user_id: Any,
    ) -> None:
        """Test request submission fails when queue doesn't exist."""
        mock_db = AsyncMock()
        mock_db.get.return_value = None
        mock_db.add = AsyncMock()

        test_client = test_client_with_mocks(mock_db=mock_db)

        body = valid_request_body.copy()
        body["queue_id"] = -1
        with authenticated_user_id(self.TEST_USER_ID):
            response = test_client.post("/api/v1/requests", json=body)

        assert response.status_code == 404
        data = response.json()
        assert f"The queue with ID '{body['queue_id']}' not found" in data["detail"]

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_queue_closed(
        self,
        test_client_with_mocks: Any,
        valid_request_body: dict[str, Any],
        security_disabled: Any,
        authenticated_user_id: Any,
    ) -> None:
        """Test request submission fails when queue is closed."""
        mock_queue = MagicMock()
        mock_queue.id = self.TEST_QUEUE_ID
        mock_queue.name = "test_queue"
        mock_queue.is_open = False

        mock_db = AsyncMock()
        mock_db.get.return_value = mock_queue
        mock_db.add = AsyncMock()

        test_client = test_client_with_mocks(mock_db=mock_db)

        with authenticated_user_id(self.TEST_USER_ID):
            response = test_client.post("/api/v1/requests", json=valid_request_body)

        assert response.status_code == 403
        data = response.json()
        assert f"The queue '{mock_queue.name}' is closed" in data["detail"]

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_duplicate_request(
        self,
        test_client_with_mocks: Any,
        valid_request_body: dict[str, Any],
        security_disabled: Any,
        authenticated_user_id: Any,
    ) -> None:
        """Test request submission fails when duplicate exists."""
        from app.database.enums import RoleName

        mock_queue = MagicMock()
        mock_queue.id = self.TEST_QUEUE_ID
        mock_queue.name = "test_queue"
        mock_queue.is_open = True

        mock_existing_request = MagicMock()
        mock_existing_request.beatmapset_id = self.TEST_BEATMAPSET_ID

        non_admin_role = MagicMock()
        non_admin_role.name = RoleName.USER.value
        mock_user = MagicMock()
        mock_user.roles = [non_admin_role]

        mock_sess = AsyncMock()
        mock_sess.execute = AsyncMock(return_value=MagicMock())

        mock_db = AsyncMock()
        mock_db.get.side_effect = [
            mock_queue,
            mock_user,
            mock_existing_request,
        ]
        mock_db.add = AsyncMock()
        mock_db.session = MockSession(session=mock_sess)

        mock_rc = AsyncMock()
        mock_rc.exists = AsyncMock(return_value=False)
        mock_rc.hset = AsyncMock(return_value=True)
        mock_rc.publish = AsyncMock(return_value=True)
        mock_rc.hgetall = AsyncMock(return_value=None)

        test_client = test_client_with_mocks(mock_rc=mock_rc, mock_db=mock_db)

        with authenticated_user_id(self.TEST_USER_ID):
            response = test_client.post("/api/v1/requests", json=valid_request_body)

        assert response.status_code == 409
        data = response.json()
        assert (
            f"The request with beatmapset ID '{self.TEST_BEATMAPSET_ID}' already exists in queue '{mock_queue.name}'"
            in data["detail"]
        )

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_task_already_processing(
        self,
        test_client_with_mocks: Any,
        valid_request_body: dict[str, Any],
        mock_osu_client: MagicMock,
        security_disabled: Any,
        authenticated_user_id: Any,
    ) -> None:
        """Test request submission fails when task is already processing."""
        from app.redis_client.models import QueueRequestHandlerTask

        mock_queue = MagicMock()
        mock_queue.id = self.TEST_QUEUE_ID
        mock_queue.name = "test_queue"
        mock_queue.is_open = True

        mock_sess = AsyncMock()
        mock_sess.execute = AsyncMock(return_value=MagicMock())

        mock_db = AsyncMock()
        mock_db.get.side_effect = [
            mock_queue,
            None,
            None,
        ]
        mock_db.add = AsyncMock()
        mock_db.session = MockSession(session=mock_sess)

        mock_rc = AsyncMock()
        mock_rc.incr = AsyncMock(return_value=2)
        mock_rc.expire = AsyncMock(return_value=True)
        mock_rc.exists = AsyncMock(return_value=True)
        mock_rc.hgetall = AsyncMock(
            return_value={
                "user_id": str(self.TEST_USER_ID),
                "beatmapset_id": str(self.TEST_BEATMAPSET_ID),
                "queue_id": str(self.TEST_QUEUE_ID),
                "comment": valid_request_body["comment"],
                "mv_checked": str(valid_request_body["mv_checked"]),
                "completed_at": "",
                "failed_at": "",
            }
        )
        mock_rc.hset = AsyncMock(return_value=True)
        mock_rc.publish = AsyncMock(return_value=True)

        mock_rc.lock_ctx = MagicMock(return_value=MockLockCtx())

        QueueRequestHandlerTask(
            user_id=self.TEST_USER_ID,
            beatmapset_id=self.TEST_BEATMAPSET_ID,
            queue_id=self.TEST_QUEUE_ID,
            comment=valid_request_body["comment"],
            mv_checked=valid_request_body["mv_checked"],
            http_request_id="",
        )

        mock_osu_client.rc = mock_rc

        async def mock_get_beatmapset_wip(*args: Any, **kwargs: Any) -> dict[str, Any]:
            beatmapset = full_beatmapset_dict()
            beatmapset["id"] = self.TEST_BEATMAPSET_ID
            return beatmapset

        mock_osu_client.get_beatmapset = AsyncMock(side_effect=mock_get_beatmapset_wip)
        mock_osu_client.__aenter__ = AsyncMock(return_value=mock_osu_client)
        mock_osu_client.__aexit__ = AsyncMock(return_value=False)

        test_client = test_client_with_mocks(mock_rc=mock_rc, mock_db=mock_db)

        with authenticated_user_id(self.TEST_USER_ID):
            with patch("api.v1.requests.OsuAPIClient", return_value=mock_osu_client):
                response = test_client.post("/api/v1/requests", json=valid_request_body)

        assert response.status_code == 409
        data = response.json()
        assert (
            f"The request with beatmapset ID '{self.TEST_BEATMAPSET_ID}' in queue '{mock_queue.name}' is currently being processed"
            in data["detail"]
        )

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_task_already_processing_but_failed(
        self,
        test_client_with_mocks: Any,
        valid_request_body: dict[str, Any],
        mock_osu_client: MagicMock,
        security_disabled: Any,
        authenticated_user_id: Any,
    ) -> None:
        """Test request submission succeeds when previous task failed."""

        mock_queue = MagicMock()
        mock_queue.id = self.TEST_QUEUE_ID
        mock_queue.name = "test_queue"
        mock_queue.is_open = True

        mock_sess = AsyncMock()
        mock_sess.execute = AsyncMock(return_value=MagicMock())

        mock_db = AsyncMock()
        mock_db.get.side_effect = [
            mock_queue,
            None,
            None,
        ]
        mock_db.add = AsyncMock()
        mock_db.session = MockSession(session=mock_sess)

        mock_rc = AsyncMock()
        mock_rc.incr = AsyncMock(return_value=2)
        mock_rc.expire = AsyncMock(return_value=True)
        mock_rc.exists = AsyncMock(return_value=True)
        mock_rc.hgetall = AsyncMock(
            return_value={
                "user_id": str(self.TEST_USER_ID),
                "beatmapset_id": str(self.TEST_BEATMAPSET_ID),
                "queue_id": str(self.TEST_QUEUE_ID),
                "comment": valid_request_body["comment"],
                "mv_checked": str(valid_request_body["mv_checked"]),
                "completed_at": "",
                "failed_at": "2024-01-01T00:00:00",
            }
        )
        mock_rc.delete = AsyncMock(return_value=True)
        mock_rc.hset = AsyncMock(return_value=True)
        mock_rc.publish = AsyncMock(return_value=True)

        mock_rc.lock_ctx = MagicMock(return_value=MockLockCtx())

        mock_osu_client.rc = mock_rc

        async def mock_get_beatmapset_wip(*args: Any, **kwargs: Any) -> dict[str, Any]:
            beatmapset = full_beatmapset_dict()
            beatmapset["id"] = self.TEST_BEATMAPSET_ID
            return beatmapset

        mock_osu_client.get_beatmapset = AsyncMock(side_effect=mock_get_beatmapset_wip)
        mock_osu_client.__aenter__ = AsyncMock(return_value=mock_osu_client)
        mock_osu_client.__aexit__ = AsyncMock(return_value=False)

        test_client = test_client_with_mocks(mock_rc=mock_rc, mock_db=mock_db)

        with authenticated_user_id(self.TEST_USER_ID):
            with patch("api.v1.requests.OsuAPIClient", return_value=mock_osu_client):
                response = test_client.post("/api/v1/requests", json=valid_request_body)

        assert response.status_code == 202
        data = response.json()
        assert "message" in data
        assert data["message"] == "Request submitted and queued for processing!"

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_bypass_security_with_flag(
        self,
        test_client_with_mocks: Any,
        valid_request_body: dict[str, Any],
        mock_osu_client: MagicMock,
        security_disabled: Any,
        authenticated_user_id: Any,
    ) -> None:
        """Test security disabled bypasses authorization."""
        mock_queue = MagicMock()
        mock_queue.id = self.TEST_QUEUE_ID
        mock_queue.name = "test_queue"
        mock_queue.is_open = True

        mock_sess = AsyncMock()
        mock_sess.execute = AsyncMock(return_value=MagicMock())

        mock_db = AsyncMock()
        mock_db.get.side_effect = [
            mock_queue,
            None,
            None,
        ]
        mock_db.add = AsyncMock()
        mock_db.session = MockSession(session=mock_sess)

        mock_rc = AsyncMock()
        mock_rc.incr = AsyncMock(return_value=1)
        mock_rc.expire = AsyncMock(return_value=True)
        mock_rc.exists = AsyncMock(return_value=False)
        mock_rc.hset = AsyncMock(return_value=True)
        mock_rc.publish = AsyncMock(return_value=True)
        mock_rc.hgetall = AsyncMock(return_value=None)

        mock_rc.lock_ctx = MagicMock(return_value=MockLockCtx())

        mock_osu_client.rc = mock_rc

        async def mock_get_beatmapset_wip(*args: Any, **kwargs: Any) -> dict[str, Any]:
            beatmapset = full_beatmapset_dict()
            beatmapset["id"] = self.TEST_BEATMAPSET_ID
            return beatmapset

        mock_osu_client.get_beatmapset = AsyncMock(side_effect=mock_get_beatmapset_wip)
        mock_osu_client.__aenter__ = AsyncMock(return_value=mock_osu_client)
        mock_osu_client.__aexit__ = AsyncMock(return_value=False)

        test_client = test_client_with_mocks(mock_rc=mock_rc, mock_db=mock_db)

        with authenticated_user_id(self.TEST_USER_ID):
            with patch("api.v1.requests.OsuAPIClient", return_value=mock_osu_client):
                response = test_client.post("/api/v1/requests", json=valid_request_body)

        assert response.status_code == 202

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_user_can_get_own_requests(
        self, test_client_with_mocks: Any, admin_user_token: Any, authenticated_user_id: Any
    ) -> None:
        """Test that user can get their own requests."""
        from app.database.schemas import RequestSchema

        mock_db = AsyncMock()
        request_data = {
            "id": 1,
            "user_id": 12345678,
            "beatmapset_id": 35965,
            "queue_id": 1,
            "status": 0,
            "mv_checked": False,
        }
        mock_request = RequestSchema.model_validate(request_data)
        mock_db.get_many = AsyncMock(return_value=[mock_request])

        mock_user = MagicMock()
        mock_user.id = 12345678
        mock_user.roles = []
        mock_db.get = AsyncMock(return_value=mock_user)

        test_client = test_client_with_mocks(mock_db=mock_db)

        with authenticated_user_id(12345678):
            headers = {"Authorization": f"Bearer {admin_user_token}"}
            response = test_client.get("/api/v1/requests", headers=headers)

        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) == 1

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_user_can_see_other_users_requests_in_a_queue(
        self, test_client_with_mocks: Any, authenticated_user_id: Any
    ) -> None:
        """Test that a non-owner authenticated user still sees all requests in a queue.

        GET /api/v1/requests is the shared data source for both the public queue
        page and the queue management page (queue-content.tsx / manage-queue-content.tsx
        in the frontend) - it must return every matching request, not just the
        caller's own submissions. Regression coverage for the 2026-07-16 incident
        where @ownership_filter() silently emptied this listing for anyone who
        wasn't the literal submitter.
        """
        from app.database.schemas import RequestSchema
        from app.security import generate_token

        mock_db = AsyncMock()
        request_data = {
            "id": 1,
            "user_id": 99999999,
            "beatmapset_id": 35965,
            "queue_id": 1,
            "status": 0,
            "mv_checked": False,
        }
        mock_request = RequestSchema.model_validate(request_data)
        mock_db.get_many = AsyncMock(return_value=[mock_request])

        mock_user = MagicMock()
        mock_user.id = 12345678
        mock_user.roles = []
        mock_db.get = AsyncMock(return_value=mock_user)

        test_client = test_client_with_mocks(mock_db=mock_db)

        with authenticated_user_id(12345678):
            headers = {"Authorization": f"Bearer {generate_token(12345678)}"}
            response = test_client.get("/api/v1/requests", headers=headers)

        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["user_id"] == 99999999

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_admin_can_get_all_requests(
        self, test_client_with_mocks: Any, admin_user_token: Any, authenticated_user_id: Any
    ) -> None:
        """Test that admin can get all requests."""
        from app.database.schemas import RequestSchema

        mock_db = AsyncMock()

        admin_request_data = {
            "id": 1,
            "user_id": 99999999,
            "beatmapset_id": 35965,
            "queue_id": 1,
            "status": 0,
            "mv_checked": False,
        }
        mock_admin_request = RequestSchema.model_validate(admin_request_data)

        user_request_data = {
            "id": 2,
            "user_id": 12345678,
            "beatmapset_id": 35966,
            "queue_id": 1,
            "status": 0,
            "mv_checked": False,
        }
        mock_user_request = RequestSchema.model_validate(user_request_data)

        mock_db.get_many = AsyncMock(return_value=[mock_admin_request, mock_user_request])

        mock_user = MagicMock()
        mock_user.id = 11111111
        admin_role = MagicMock()
        admin_role.name = "admin"
        mock_user.roles = [admin_role]
        mock_db.get = AsyncMock(return_value=mock_user)

        test_client = test_client_with_mocks(mock_db=mock_db)

        with authenticated_user_id(11111111):
            headers = {"Authorization": f"Bearer {admin_user_token}"}
            response = test_client.get("/api/v1/requests", headers=headers)

        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) == 2

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_get_request_by_id(
        self, test_client_with_mocks: Any, admin_user_token: Any, authenticated_user_id: Any
    ) -> None:
        """Test GET /api/v1/requests/{id} returns specific request."""
        from app.database.schemas import RequestSchema
        from app.security import decode_token

        mock_db = AsyncMock()

        request_data = {
            "id": 1,
            "user_id": 12345678,
            "beatmapset_id": 35965,
            "queue_id": 1,
            "status": 0,
            "mv_checked": False,
        }

        mock_request = RequestSchema.model_validate(request_data)

        decoded_token = decode_token(admin_user_token)
        user_id = int(decoded_token["sub"])
        mock_user = MagicMock()
        mock_user.id = user_id
        admin_role = MagicMock()
        admin_role.name = "admin"
        mock_user.roles = [admin_role]

        async def mock_get(model: Any, **kwargs: Any) -> Any:
            if model.__name__ == "Request":
                return mock_request
            return mock_user

        mock_db.get = AsyncMock(side_effect=mock_get)

        test_client = test_client_with_mocks(mock_db=mock_db)

        with authenticated_user_id(user_id):
            headers = {"Authorization": f"Bearer {admin_user_token}"}
            response = test_client.get("/api/v1/requests/1", headers=headers)

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == 1

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_get_request_not_found(
        self, test_client_with_mocks: Any, admin_user_token: Any
    ) -> None:
        """Test GET /api/v1/requests/{id} returns 404 for non-existent request."""
        from app.database.models import Request

        mock_db = AsyncMock()

        async def mock_get(model: Any, **kwargs: Any) -> Any:
            if model == Request:
                return None
            mock_user = MagicMock()
            mock_user.id = 11111111
            admin_role = MagicMock()
            admin_role.name = "admin"
            mock_user.roles = [admin_role]
            return mock_user

        mock_db.get = AsyncMock(side_effect=mock_get)

        test_client = test_client_with_mocks(mock_db=mock_db)

        headers = {"Authorization": f"Bearer {admin_user_token}"}
        response = test_client.get("/api/v1/requests/999999", headers=headers)

        assert response.status_code == 404
        data = response.json()
        assert "not found" in data["detail"].lower()


class TestRequestsPatchIntegration:
    """Integration tests for PATCH /api/v1/requests/{id} endpoint."""

    TEST_REQUEST_ID = 1

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_admin_can_update_request_status(
        self, test_client_with_mocks: Any, admin_user_token: Any, authenticated_user_id: Any
    ) -> None:
        """Test admin can update request status."""
        from app.database.models import Request
        from app.database.schemas import RequestSchema

        mock_db = AsyncMock()

        request_data = {
            "id": self.TEST_REQUEST_ID,
            "user_id": 12345678,
            "beatmapset_id": 35965,
            "queue_id": 1,
            "status": 0,
            "mv_checked": False,
        }

        mock_request = RequestSchema.model_validate(request_data)

        mock_user = MagicMock()
        mock_user.id = 11111111
        admin_role = MagicMock()
        admin_role.name = "admin"
        mock_user.roles = [admin_role]

        async def mock_get(model: Any, **kwargs: Any) -> Any:
            if model == Request:
                return mock_request
            return mock_user

        mock_db.get = AsyncMock(side_effect=mock_get)
        session = _status_change_session(changed=[self.TEST_REQUEST_ID])
        mock_db.session = MockSession(session)

        test_client = test_client_with_mocks(mock_db=mock_db)

        with authenticated_user_id(11111111):
            headers = {"Authorization": f"Bearer {admin_user_token}"}
            response = test_client.patch(
                f"/api/v1/requests/{self.TEST_REQUEST_ID}", json={"status": 1}, headers=headers
            )

        assert response.status_code == 200
        data = response.json()
        assert "updated successfully" in data["message"].lower()
        session.execute.assert_awaited_once()

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_non_admin_gets_forbidden_on_request_patch(
        self, test_client_with_mocks: Any, admin_user_token: Any, authenticated_user_id: Any
    ) -> None:
        """Test non-admin user gets 403 Forbidden on another user's request."""
        from app.database.models import Queue, Request
        from app.database.schemas import RequestSchema
        from app.security import generate_token

        mock_db = AsyncMock()

        mock_request = RequestSchema.model_validate(
            {
                "id": self.TEST_REQUEST_ID,
                "user_id": 12345678,
                "beatmapset_id": 35965,
                "queue_id": 1,
                "status": 0,
                "mv_checked": False,
            }
        )
        mock_request.queue = MagicMock(id=1, user_id=12345678)

        mock_user = MagicMock()
        mock_user.id = 99999999
        mock_user.roles = []

        async def mock_get(model: Any, **kwargs: Any) -> Any:
            if model == Request:
                return mock_request
            if model == Queue:
                return None
            return mock_user

        mock_db.get = AsyncMock(side_effect=mock_get)

        test_client = test_client_with_mocks(mock_db=mock_db)

        with authenticated_user_id(99999999):
            headers = {"Authorization": f"Bearer {generate_token(99999999)}"}
            response = test_client.patch(
                f"/api/v1/requests/{self.TEST_REQUEST_ID}", json={"status": 1}, headers=headers
            )

        assert response.status_code == 403
        data = response.json()
        assert (
            "forbidden" in data.get("detail", "").lower()
            or "not authorized" in data.get("detail", "").lower()
        )

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_missing_request_is_not_found(
        self, test_client_with_mocks: Any, authenticated_user_id: Any
    ) -> None:
        """Test a missing request is 404 for callers who are not admins."""
        from app.database.models import Request
        from app.security import generate_token

        mock_db = AsyncMock()

        mock_user = MagicMock()
        mock_user.id = 99999999
        mock_user.roles = []

        async def mock_get(model: Any, **kwargs: Any) -> Any:
            if model == Request:
                return None
            return mock_user

        mock_db.get = AsyncMock(side_effect=mock_get)

        test_client = test_client_with_mocks(mock_db=mock_db)

        with authenticated_user_id(99999999):
            headers = {"Authorization": f"Bearer {generate_token(99999999)}"}
            response = test_client.patch(
                "/api/v1/requests/999999", json={"status": 1}, headers=headers
            )

        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_invalid_status_is_rejected_before_the_handler(
        self,
        test_client_with_mocks: Any,
        admin_user_token: Any,
        authenticated_user_id: Any,
        monkeypatch: Any,
    ) -> None:
        """Test the spec rejects a status outside the enum."""
        monkeypatch.setenv("GRAVEBOARDS_USE_PRODUCTION_VALIDATOR", "1")
        test_client = test_client_with_mocks(mock_db=AsyncMock())

        with authenticated_user_id(11111111):
            headers = {"Authorization": f"Bearer {admin_user_token}"}
            response = test_client.patch(
                f"/api/v1/requests/{self.TEST_REQUEST_ID}",
                json={"status": 99},
                headers=headers,
            )

        assert response.status_code == 400

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_queue_owner_can_update_request_via_override(
        self, test_client_with_mocks: Any, admin_user_token: Any, authenticated_user_id: Any
    ) -> None:
        """Test queue owner can update request via override."""
        from app.database.models import Queue, Request
        from app.database.schemas import RequestSchema

        mock_db = AsyncMock()

        request_data = {
            "id": self.TEST_REQUEST_ID,
            "user_id": 12345678,
            "beatmapset_id": 35965,
            "queue_id": 1,
            "status": 0,
            "mv_checked": False,
        }

        mock_request = RequestSchema.model_validate(request_data)
        mock_request.queue = MagicMock()
        mock_request.queue.user_id = 99999999

        mock_queue = MagicMock()
        mock_queue.id = 1
        mock_queue.user_id = 99999999

        mock_user = MagicMock()
        mock_user.id = 99999999
        mock_user.roles = []

        async def mock_get(model: Any, **kwargs: Any) -> Any:
            if model == Request:
                if kwargs.get("id") == self.TEST_REQUEST_ID:
                    if kwargs.get("_include", {}).get("queue"):
                        return mock_request
                    return mock_request
            elif model == Queue:
                return mock_queue
            return mock_user

        mock_db.get = AsyncMock(side_effect=mock_get)
        session = _status_change_session(changed=[self.TEST_REQUEST_ID])
        mock_db.session = MockSession(session)

        test_client = test_client_with_mocks(mock_db=mock_db)

        with authenticated_user_id(99999999):
            headers = {"Authorization": f"Bearer {admin_user_token}"}
            response = test_client.patch(
                f"/api/v1/requests/{self.TEST_REQUEST_ID}", json={"status": 1}, headers=headers
            )

        assert response.status_code == 200
        data = response.json()
        assert "updated successfully" in data["message"].lower()


class TestRequestsStatusPermissions:
    """Who may set which status through PATCH /api/v1/requests/{id}."""

    REQUESTER_ID = 12345678
    STAFF_ID = 99999999

    def _patch(
        self,
        test_client_with_mocks: Any,
        authenticated_user_id: Any,
        *,
        caller: int,
        current: int,
        target: int,
        changed_by: int | None = None,
        groups: list[dict[str, Any]] | None = None,
        updated: bool = True,
        from_status: int | None = None,
        queue_open: bool = True,
        snapshot_status: str = "pending",
    ) -> tuple[Any, MagicMock]:
        from app.database.models import BeatmapsetSnapshot, Profile, Queue, Request
        from app.database.schemas import RequestSchema
        from app.security import generate_token

        mock_request = RequestSchema.model_validate(
            {
                "id": 1,
                "user_id": self.REQUESTER_ID,
                "beatmapset_id": 35965,
                "beatmapset_snapshot_id": 7,
                "queue_id": 1,
                "status": current,
                "status_changed_by_user_id": changed_by,
                "mv_checked": False,
            }
        )
        mock_request.queue = MagicMock(id=1)
        session = _status_change_session(changed=[1] if updated else [])

        async def mock_get(model: Any, **kwargs: Any) -> Any:
            if model == Request:
                return mock_request
            if model == Queue:
                if "_where" in kwargs:
                    return MagicMock(id=1) if caller == self.STAFF_ID else None
                return MagicMock(id=1, is_open=queue_open)
            if model == Profile:
                return MagicMock(groups=groups)
            if model == BeatmapsetSnapshot:
                return MagicMock(beatmap_snapshots=[MagicMock(mode="osu")], status=snapshot_status)
            return MagicMock(id=caller, roles=[])

        mock_db = AsyncMock()
        mock_db.get = AsyncMock(side_effect=mock_get)
        mock_db.session = MockSession(session)
        test_client = test_client_with_mocks(mock_db=mock_db)

        with authenticated_user_id(caller):
            response = test_client.patch(
                "/api/v1/requests/1",
                params={} if from_status is None else {"from_status": from_status},
                json={"status": target},
                headers={"Authorization": f"Bearer {generate_token(caller)}"},
            )

        return response, session

    @pytest.mark.integration
    @pytest.mark.parametrize(
        ("current", "target", "changed_by"),
        [(0, -2, None), (-2, 0, REQUESTER_ID)],
        ids=["cancel-pending", "reopen-own-cancellation"],
    )
    def test_requester_allowed(
        self,
        test_client_with_mocks: Any,
        authenticated_user_id: Any,
        current: int,
        target: int,
        changed_by: int | None,
    ) -> None:
        response, session = self._patch(
            test_client_with_mocks,
            authenticated_user_id,
            caller=self.REQUESTER_ID,
            current=current,
            target=target,
            changed_by=changed_by,
        )

        assert response.status_code == 200
        session.execute.assert_awaited_once()

    @pytest.mark.integration
    @pytest.mark.parametrize(
        ("queue_open", "snapshot_status", "expected"),
        [(False, "pending", 403), (True, "ranked", 400)],
        ids=["closed-queue", "ranked-map"],
    )
    def test_reopening_is_refused_when_the_request_cannot_be_resubmitted(
        self,
        test_client_with_mocks: Any,
        authenticated_user_id: Any,
        queue_open: bool,
        snapshot_status: str,
        expected: int,
    ) -> None:
        response, session = self._patch(
            test_client_with_mocks,
            authenticated_user_id,
            caller=self.REQUESTER_ID,
            current=-2,
            target=0,
            changed_by=self.REQUESTER_ID,
            queue_open=queue_open,
            snapshot_status=snapshot_status,
        )

        assert response.status_code == expected
        session.execute.assert_not_awaited()

    @pytest.mark.integration
    @pytest.mark.parametrize(
        ("current", "target", "changed_by"),
        [(1, -2, None), (0, 1, None), (-2, 0, STAFF_ID)],
        ids=["cancel-accepted", "accept-own", "reopen-queue-cancellation"],
    )
    def test_requester_refused(
        self,
        test_client_with_mocks: Any,
        authenticated_user_id: Any,
        current: int,
        target: int,
        changed_by: int | None,
    ) -> None:
        response, session = self._patch(
            test_client_with_mocks,
            authenticated_user_id,
            caller=self.REQUESTER_ID,
            current=current,
            target=target,
            changed_by=changed_by,
        )

        assert response.status_code == 403
        session.execute.assert_not_awaited()

    @pytest.mark.integration
    @pytest.mark.parametrize(
        ("groups", "expected"),
        [([{"identifier": "bng", "playmodes": ["osu"]}], 200), (None, 403)],
        ids=["nominator", "not-a-nominator"],
    )
    def test_nomination_requires_a_nominating_group(
        self,
        test_client_with_mocks: Any,
        authenticated_user_id: Any,
        groups: list[dict[str, Any]] | None,
        expected: int,
    ) -> None:
        response, _ = self._patch(
            test_client_with_mocks,
            authenticated_user_id,
            caller=self.STAFF_ID,
            current=2,
            target=3,
            groups=groups,
        )

        assert response.status_code == expected

    @pytest.mark.integration
    def test_conflict_when_the_status_changed_meanwhile(
        self, test_client_with_mocks: Any, authenticated_user_id: Any
    ) -> None:
        response, _ = self._patch(
            test_client_with_mocks,
            authenticated_user_id,
            caller=self.REQUESTER_ID,
            current=0,
            target=-2,
            updated=False,
        )

        assert response.status_code == 409

    @pytest.mark.integration
    @pytest.mark.parametrize(
        ("from_status", "expected"), [(-2, 200), (0, 409)], ids=["current", "stale"]
    )
    def test_change_chosen_from_a_stale_status_is_refused(
        self,
        test_client_with_mocks: Any,
        authenticated_user_id: Any,
        from_status: int,
        expected: int,
    ) -> None:
        # Staff still see a pending request the requester has since cancelled.
        response, session = self._patch(
            test_client_with_mocks,
            authenticated_user_id,
            caller=self.STAFF_ID,
            current=-2,
            target=1,
            changed_by=self.REQUESTER_ID,
            from_status=from_status,
        )

        assert response.status_code == expected
        assert session.execute.await_count == (1 if expected == 200 else 0)


# Unit tests
@pytest.mark.integration
@pytest.mark.asyncio
async def test_request_model_creation() -> None:
    from app.database.models import Request

    request = Request(user_id=12345678, beatmapset_id=35965, queue_id=1, status=0)

    assert request.user_id == 12345678
    assert request.beatmapset_id == 35965
    assert request.queue_id == 1
    assert request.status == 0


@pytest.mark.integration
@pytest.mark.asyncio
async def test_request_with_comment() -> None:
    from app.database.models import Request

    request = Request(
        user_id=12345678, beatmapset_id=35965, queue_id=1, comment="Please rank this beatmapset!"
    )

    assert request.comment == "Please rank this beatmapset!"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_request_mv_checked() -> None:
    from app.database.models import Request

    request = Request(user_id=12345678, beatmapset_id=35965, queue_id=1, mv_checked=False)

    assert not request.mv_checked

    request.mv_checked = True
    assert request.mv_checked


@pytest.mark.integration
@pytest.mark.asyncio
async def test_request_status_values() -> None:
    from app.database.models import Request

    request = Request(user_id=12345678, beatmapset_id=35965, queue_id=1, status=0)

    assert request.status == 0

    request.status = 1
    assert request.status == 1

    request.status = 2
    assert request.status == 2


@pytest.mark.integration
@pytest.mark.asyncio
async def test_request_relationships() -> None:
    from app.database.models import Request

    request = Request(user_id=12345678, beatmapset_id=35965, queue_id=1)

    assert hasattr(request, "beatmapset_snapshot")
    assert hasattr(request, "user_profile")
    assert hasattr(request, "queue")


@pytest.mark.integration
@pytest.mark.asyncio
async def test_request_unique_constraint() -> None:
    from app.database.models import Queue, Request

    queue = Queue(user_id=12345678, name="Test Queue")

    request1 = Request(user_id=12345678, beatmapset_id=35965, queue_id=queue.id)

    request2 = Request(user_id=12345678, beatmapset_id=99999, queue_id=queue.id)

    assert request1.beatmapset_id != request2.beatmapset_id
    assert request1.queue_id == request2.queue_id


class TestRequestsTasksIntegration:
    """Integration tests for GET /api/v1/requests/tasks endpoints."""

    TEST_QUEUE_ID = 1
    TEST_BEATMAPSET_ID = 35965
    TEST_USER_ID = 12345678

    @pytest.fixture
    def mock_rc_with_task(self) -> AsyncMock:
        """Create a mock Redis client with a task."""
        from unittest.mock import AsyncMock

        from app.redis_client.models import QueueRequestHandlerTask

        task = QueueRequestHandlerTask(
            user_id=self.TEST_USER_ID,
            beatmapset_id=self.TEST_BEATMAPSET_ID,
            queue_id=self.TEST_QUEUE_ID,
            comment="Please rank this beatmapset!",
            mv_checked=False,
            http_request_id="",
        )

        mock_rc = AsyncMock()
        mock_rc.paginate_scan = AsyncMock(
            return_value=[f"QUEUE_REQUEST_HANDLER_TASK:{task.hashed_id}"]
        )
        mock_rc.hgetall = AsyncMock(return_value=task.serialize())

        return mock_rc

    @pytest.fixture
    def admin_user(self) -> MagicMock:
        """Create a mock admin user."""
        from unittest.mock import MagicMock

        from app.database.enums import RoleName

        mock_user = MagicMock()
        mock_user.id = 11111111
        admin_role = MagicMock()
        admin_role.name = RoleName.ADMIN.value
        mock_user.roles = [admin_role]

        return mock_user

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_admin_get_all_tasks(
        self,
        test_client_with_mocks: Any,
        admin_user_token: Any,
        mock_rc_with_task: AsyncMock,
        admin_user: MagicMock,
        authenticated_user_id: Any,
    ) -> None:
        """Test GET /api/v1/requests/tasks returns all tasks."""
        mock_db = AsyncMock()
        mock_db.get = AsyncMock(return_value=admin_user)

        test_client = test_client_with_mocks(mock_rc=mock_rc_with_task, mock_db=mock_db)

        with authenticated_user_id(11111111):
            headers = {"Authorization": f"Bearer {admin_user_token}"}
            response = test_client.get("/api/v1/requests/tasks", headers=headers)

        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["user_id"] == self.TEST_USER_ID
        assert data[0]["beatmapset_id"] == self.TEST_BEATMAPSET_ID
        assert data[0]["queue_id"] == self.TEST_QUEUE_ID

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_admin_get_all_tasks_empty(
        self,
        test_client_with_mocks: Any,
        admin_user_token: Any,
        admin_user: MagicMock,
        authenticated_user_id: Any,
    ) -> None:
        """Test GET /api/v1/requests/tasks returns empty list when no tasks exist."""
        mock_rc = AsyncMock()
        mock_rc.paginate_scan = AsyncMock(return_value=[])

        mock_db = AsyncMock()
        mock_db.get = AsyncMock(return_value=admin_user)

        test_client = test_client_with_mocks(mock_rc=mock_rc, mock_db=mock_db)

        with authenticated_user_id(11111111):
            headers = {"Authorization": f"Bearer {admin_user_token}"}
            response = test_client.get("/api/v1/requests/tasks", headers=headers)

        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) == 0

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_admin_get_task_by_hashed_id(
        self,
        test_client_with_mocks: Any,
        admin_user_token: Any,
        mock_rc_with_task: AsyncMock,
        authenticated_user_id: Any,
    ) -> None:
        """Test GET /api/v1/requests/tasks/{hashed_id} returns specific task."""

        mock_db = AsyncMock()
        admin_user = MagicMock()
        admin_user.id = 11111111
        admin_role = MagicMock()
        admin_role.name = "admin"
        admin_user.roles = [admin_role]
        mock_db.get = AsyncMock(return_value=admin_user)

        test_client = test_client_with_mocks(mock_rc=mock_rc_with_task, mock_db=mock_db)

        with authenticated_user_id(11111111):
            headers = {"Authorization": f"Bearer {admin_user_token}"}
            response = test_client.get("/api/v1/requests/tasks/12345", headers=headers)

        assert response.status_code == 200
        data = response.json()
        assert data["user_id"] == self.TEST_USER_ID
        assert data["beatmapset_id"] == self.TEST_BEATMAPSET_ID
        assert data["queue_id"] == self.TEST_QUEUE_ID
        assert data["comment"] == "Please rank this beatmapset!"
        assert data["mv_checked"] is False

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_task_not_found(
        self, test_client_with_mocks: Any, admin_user_token: Any, authenticated_user_id: Any
    ) -> None:
        """Test 404 when task doesn't exist."""
        mock_rc = AsyncMock()
        mock_rc.hgetall = AsyncMock(return_value=None)

        test_client = test_client_with_mocks(mock_rc=mock_rc)

        with authenticated_user_id(11111111):
            headers = {"Authorization": f"Bearer {admin_user_token}"}
            response = test_client.get("/api/v1/requests/tasks/999999", headers=headers)

        assert response.status_code == 404
        data = response.json()
        assert "not found" in data["detail"].lower()

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_non_owner_get_task_is_not_found(
        self,
        test_client_with_mocks: Any,
        mock_rc_with_task: AsyncMock,
        authenticated_user_id: Any,
    ) -> None:
        """Test that a non-owner sees someone else's task as not found."""
        from app.security import generate_token

        non_admin = MagicMock()
        non_admin.id = 99999999
        non_admin.roles = []

        mock_db = AsyncMock()
        mock_db.get = AsyncMock(return_value=non_admin)

        test_client = test_client_with_mocks(mock_rc=mock_rc_with_task, mock_db=mock_db)

        with authenticated_user_id(99999999):
            headers = {"Authorization": f"Bearer {generate_token(99999999)}"}
            response = test_client.get("/api/v1/requests/tasks/12345", headers=headers)

        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_non_admin_user_gets_forbidden(
        self, test_client_with_mocks: Any, authenticated_user_id: Any
    ) -> None:
        """Test that non-admin user gets 403 Forbidden on task endpoints."""
        from app.security import generate_token

        test_client = test_client_with_mocks()

        with authenticated_user_id(99999999):
            headers = {"Authorization": f"Bearer {generate_token(99999999)}"}
            response = test_client.get("/api/v1/requests/tasks", headers=headers)

        assert response.status_code == 403
        data = response.json()
        assert (
            "forbidden" in data.get("detail", "").lower()
            or "not authorized" in data.get("detail", "").lower()
        )
