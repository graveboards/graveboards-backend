from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.database.models import Queue


@pytest.mark.integration
@pytest.mark.asyncio
async def test_queue_model_creation() -> None:
    queue = Queue(
        user_id=12345678, name="Test Queue", description="A test queue", visibility=0, is_open=True
    )

    assert queue.user_id == 12345678
    assert queue.name == "Test Queue"
    assert queue.description == "A test queue"
    assert queue.visibility == 0
    assert queue.is_open


@pytest.mark.integration
@pytest.mark.asyncio
async def test_queue_visibility_enum() -> None:
    queue = Queue(user_id=12345678, name="Test Queue", visibility=0)
    assert queue.visibility == 0

    queue.visibility = 1
    assert queue.visibility == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_queue_open_close() -> None:
    queue = Queue(user_id=12345678, name="Test Queue", is_open=True)

    assert queue.is_open

    queue.is_open = False
    assert not queue.is_open


@pytest.mark.integration
@pytest.mark.asyncio
async def test_queue_relationships() -> None:
    queue = Queue(user_id=12345678, name="Test Queue")

    assert hasattr(queue, "requests")
    assert hasattr(queue, "managers")
    assert hasattr(queue, "user_profile")
    assert hasattr(queue, "manager_profiles")


@pytest.mark.integration
@pytest.mark.asyncio
async def test_queue_unique_constraint() -> None:
    queue1 = Queue(user_id=12345678, name="Test Queue")

    queue2 = Queue(user_id=12345678, name="Different Queue")

    assert queue1.user_id == queue2.user_id
    assert queue1.name != queue2.name


@pytest.mark.integration
@pytest.mark.asyncio
async def test_queue_timestamp_fields() -> None:
    queue = Queue(user_id=12345678, name="Test Queue")

    assert hasattr(queue, "created_at")
    assert hasattr(queue, "updated_at")


class TestQueuesPatchIntegration:
    """Integration tests for PATCH /api/v1/queues/{id} endpoint."""

    TEST_QUEUE_ID = 1

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_admin_can_update_queue(
        self, test_client_with_mocks: Any, admin_user_token: Any
    ) -> None:
        """Test admin can update queue."""
        from app.database.models import Queue

        mock_db = AsyncMock()

        mock_queue = MagicMock()
        mock_queue.id = self.TEST_QUEUE_ID
        mock_queue.user_id = 12345678
        mock_queue.name = "Test Queue"
        mock_queue.description = "Original description"
        mock_queue.visibility = 0
        mock_queue.is_open = True

        mock_user = MagicMock()
        mock_user.id = 11111111
        admin_role = MagicMock()
        admin_role.name = "admin"
        mock_user.roles = [admin_role]

        async def mock_get(model: Any, **kwargs: Any) -> Any:
            if model == Queue:
                return mock_queue
            return mock_user

        mock_db.get = AsyncMock(side_effect=mock_get)
        mock_db.update = AsyncMock()

        test_client = test_client_with_mocks(mock_db=mock_db)

        with (
            patch(
                "app.security.decorators.role_authorization.get_authenticated_user_id",
                return_value=11111111,
            ),
            patch(
                "app.security.decorators.auth_context.get_authenticated_user_id",
                return_value=11111111,
            ),
            patch(
                "app.security.decorators.ownership_authorization.get_authenticated_user_id",
                return_value=11111111,
            ),
            patch(
                "app.security.decorators.ownership_filter.get_authenticated_user_id",
                return_value=11111111,
            ),
            patch("app.security.decorators.utils.get_authenticated_user_id", return_value=11111111),
        ):
            headers = {"Authorization": f"Bearer {admin_user_token}"}
            response = test_client.patch(
                f"/api/v1/queues/{self.TEST_QUEUE_ID}",
                json={"name": "Updated Queue"},
                headers=headers,
            )

        assert response.status_code == 200
        data = response.json()
        assert (
            "updated successfully" in data["message"].lower()
            or "no changes" in data["message"].lower()
        )
        mock_db.update.assert_called_once()

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_admin_can_disable_auto_reject_ranked(
        self, test_client_with_mocks: Any, admin_user_token: Any
    ) -> None:
        """Test admin can toggle automatic rejection for a queue."""
        from app.database.models import Queue

        mock_db = AsyncMock()

        mock_queue = MagicMock()
        mock_queue.id = self.TEST_QUEUE_ID
        mock_queue.user_id = 12345678
        mock_queue.name = "Test Queue"
        mock_queue.description = "Original description"
        mock_queue.visibility = 0
        mock_queue.is_open = True
        mock_queue.auto_reject_ranked = True

        mock_user = MagicMock()
        mock_user.id = 11111111
        admin_role = MagicMock()
        admin_role.name = "admin"
        mock_user.roles = [admin_role]

        async def mock_get(model: Any, **kwargs: Any) -> Any:
            if model == Queue:
                return mock_queue
            return mock_user

        mock_db.get = AsyncMock(side_effect=mock_get)
        mock_db.update = AsyncMock()

        test_client = test_client_with_mocks(mock_db=mock_db)

        with (
            patch(
                "app.security.decorators.role_authorization.get_authenticated_user_id",
                return_value=11111111,
            ),
            patch(
                "app.security.decorators.auth_context.get_authenticated_user_id",
                return_value=11111111,
            ),
            patch(
                "app.security.decorators.ownership_authorization.get_authenticated_user_id",
                return_value=11111111,
            ),
            patch(
                "app.security.decorators.ownership_filter.get_authenticated_user_id",
                return_value=11111111,
            ),
            patch("app.security.decorators.utils.get_authenticated_user_id", return_value=11111111),
        ):
            headers = {"Authorization": f"Bearer {admin_user_token}"}
            response = test_client.patch(
                f"/api/v1/queues/{self.TEST_QUEUE_ID}",
                json={"auto_reject_ranked": False},
                headers=headers,
            )

        assert response.status_code == 200
        mock_db.update.assert_called_once_with(Queue, self.TEST_QUEUE_ID, auto_reject_ranked=False)

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_queue_owner_can_update_queue(
        self, test_client_with_mocks: Any, admin_user_token: Any
    ) -> None:
        """Test queue owner can update queue."""
        from app.database.models import Queue

        mock_db = AsyncMock()

        mock_queue = MagicMock()
        mock_queue.id = self.TEST_QUEUE_ID
        mock_queue.user_id = 99999999
        mock_queue.name = "Test Queue"
        mock_queue.description = "Original description"
        mock_queue.visibility = 0
        mock_queue.is_open = True

        mock_user = MagicMock()
        mock_user.id = 99999999
        mock_user.roles = []

        async def mock_get(model: Any, **kwargs: Any) -> Any:
            if model == Queue:
                return mock_queue
            return mock_user

        mock_db.get = AsyncMock(side_effect=mock_get)
        mock_db.update = AsyncMock()

        test_client = test_client_with_mocks(mock_db=mock_db)

        with (
            patch(
                "app.security.decorators.role_authorization.get_authenticated_user_id",
                return_value=99999999,
            ),
            patch(
                "app.security.decorators.auth_context.get_authenticated_user_id",
                return_value=99999999,
            ),
            patch(
                "app.security.decorators.ownership_authorization.get_authenticated_user_id",
                return_value=99999999,
            ),
            patch(
                "app.security.decorators.ownership_filter.get_authenticated_user_id",
                return_value=99999999,
            ),
            patch("app.security.decorators.utils.get_authenticated_user_id", return_value=99999999),
        ):
            headers = {"Authorization": f"Bearer {admin_user_token}"}
            response = test_client.patch(
                f"/api/v1/queues/{self.TEST_QUEUE_ID}",
                json={"description": "Updated description"},
                headers=headers,
            )

        assert response.status_code == 200
        data = response.json()
        assert (
            "updated successfully" in data["message"].lower()
            or "no changes" in data["message"].lower()
        )

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_non_admin_gets_forbidden_on_queue_patch(
        self,
        test_client_with_mocks: Any,
        admin_user_token: Any,
    ) -> None:
        """Test non-admin user gets 403 Forbidden on queue patch."""
        from app.security import generate_token

        mock_db = AsyncMock()

        mock_user = MagicMock()
        mock_user.id = 88888888
        mock_user.roles = []

        async def mock_get(model: Any, **kwargs: Any) -> Any:
            return mock_user

        mock_db.get = AsyncMock(side_effect=mock_get)

        test_client = test_client_with_mocks(mock_db=mock_db)

        with (
            patch(
                "app.security.decorators.role_authorization.get_authenticated_user_id",
                return_value=88888888,
            ),
            patch(
                "app.security.decorators.auth_context.get_authenticated_user_id",
                return_value=88888888,
            ),
            patch(
                "app.security.decorators.ownership_authorization.get_authenticated_user_id",
                return_value=88888888,
            ),
            patch(
                "app.security.decorators.ownership_filter.get_authenticated_user_id",
                return_value=88888888,
            ),
            patch("app.security.decorators.utils.get_authenticated_user_id", return_value=88888888),
        ):
            headers = {"Authorization": f"Bearer {generate_token(88888888)}"}
            response = test_client.patch(
                f"/api/v1/queues/{self.TEST_QUEUE_ID}",
                json={"name": "Hacked Queue"},
                headers=headers,
            )

        assert response.status_code == 403
        data = response.json()
        assert (
            "forbidden" in data.get("detail", "").lower()
            or "not authorized" in data.get("detail", "").lower()
        )


class TestQueuesPostIntegration:
    """Integration tests for POST /api/v1/queues endpoint."""

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_admin_can_create_queue(
        self, test_client_with_mocks: Any, admin_user_token: Any
    ) -> None:
        """Test admin can create a new queue."""
        from app.database.models import Queue

        mock_db = AsyncMock()

        async def mock_get(model: Any, **kwargs: Any) -> Any:
            if model == Queue:
                return None
            mock_user = MagicMock()
            mock_user.id = 11111111
            admin_role = MagicMock()
            admin_role.name = "admin"
            mock_user.roles = [admin_role]
            return mock_user

        mock_db.get = AsyncMock(side_effect=mock_get)
        mock_db.add = AsyncMock()

        test_client = test_client_with_mocks(mock_db=mock_db)

        with (
            patch(
                "app.security.decorators.role_authorization.get_authenticated_user_id",
                return_value=11111111,
            ),
            patch(
                "app.security.decorators.auth_context.get_authenticated_user_id",
                return_value=11111111,
            ),
            patch(
                "app.security.decorators.ownership_authorization.get_authenticated_user_id",
                return_value=11111111,
            ),
            patch(
                "app.security.decorators.ownership_filter.get_authenticated_user_id",
                return_value=11111111,
            ),
            patch("app.security.decorators.utils.get_authenticated_user_id", return_value=11111111),
        ):
            headers = {"Authorization": f"Bearer {admin_user_token}"}
            response = test_client.post(
                "/api/v1/queues", json={"name": "New Queue", "user_id": 12345678}, headers=headers
            )

        assert response.status_code == 201
        data = response.json()
        assert "added successfully" in data["message"].lower()
        mock_db.add.assert_called_once()

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_non_admin_cannot_create_queue(self, test_client_with_mocks: Any) -> None:
        """Test non-admin gets 403 on queue creation."""
        from app.security import generate_token

        mock_db = AsyncMock()

        mock_user = MagicMock()
        mock_user.id = 88888888
        mock_user.roles = []

        async def mock_get(model: Any, **kwargs: Any) -> Any:
            return mock_user

        mock_db.get = AsyncMock(side_effect=mock_get)

        test_client = test_client_with_mocks(mock_db=mock_db)

        with (
            patch(
                "app.security.decorators.role_authorization.get_authenticated_user_id",
                return_value=88888888,
            ),
            patch(
                "app.security.decorators.auth_context.get_authenticated_user_id",
                return_value=88888888,
            ),
            patch(
                "app.security.decorators.ownership_authorization.get_authenticated_user_id",
                return_value=88888888,
            ),
            patch(
                "app.security.decorators.ownership_filter.get_authenticated_user_id",
                return_value=88888888,
            ),
            patch("app.security.decorators.utils.get_authenticated_user_id", return_value=88888888),
        ):
            headers = {"Authorization": f"Bearer {generate_token(88888888)}"}
            response = test_client.post(
                "/api/v1/queues",
                json={"name": "Hacked Queue", "user_id": 12345678},
                headers=headers,
            )

        assert response.status_code == 403
        data = response.json()
        assert (
            "forbidden" in data.get("detail", "").lower()
            or "not authorized" in data.get("detail", "").lower()
        )

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_create_queue_with_all_fields(
        self, test_client_with_mocks: Any, admin_user_token: Any
    ) -> None:
        """Test queue creation with all optional fields."""
        from app.database.models import Queue

        mock_db = AsyncMock()

        async def mock_get(model: Any, **kwargs: Any) -> Any:
            if model == Queue:
                return None
            mock_user = MagicMock()
            mock_user.id = 11111111
            admin_role = MagicMock()
            admin_role.name = "admin"
            mock_user.roles = [admin_role]
            return mock_user

        mock_db.get = AsyncMock(side_effect=mock_get)
        mock_db.add = AsyncMock()

        test_client = test_client_with_mocks(mock_db=mock_db)

        with (
            patch(
                "app.security.decorators.role_authorization.get_authenticated_user_id",
                return_value=11111111,
            ),
            patch(
                "app.security.decorators.auth_context.get_authenticated_user_id",
                return_value=11111111,
            ),
            patch(
                "app.security.decorators.ownership_authorization.get_authenticated_user_id",
                return_value=11111111,
            ),
            patch(
                "app.security.decorators.ownership_filter.get_authenticated_user_id",
                return_value=11111111,
            ),
            patch("app.security.decorators.utils.get_authenticated_user_id", return_value=11111111),
        ):
            headers = {"Authorization": f"Bearer {admin_user_token}"}
            response = test_client.post(
                "/api/v1/queues",
                json={
                    "name": "Full Queue",
                    "user_id": 12345678,
                    "description": "A queue with all fields",
                    "visibility": 1,
                },
                headers=headers,
            )

        assert response.status_code == 201
        data = response.json()
        assert "added successfully" in data["message"].lower()


class TestQueuesGetIntegration:
    """Integration tests for GET /api/v1/queues/{id} endpoint."""

    TEST_QUEUE_ID = 1

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_get_queue_by_id(
        self, test_client_with_mocks: Any, admin_user_token: Any
    ) -> None:
        """Test GET /api/v1/queues/{id} returns specific queue."""
        from app.database.models import Queue
        from app.database.schemas import QueueSchema

        mock_db = AsyncMock()

        queue_data = {
            "id": self.TEST_QUEUE_ID,
            "user_id": 12345678,
            "name": "Test Queue",
            "description": "A test queue",
            "visibility": 0,
            "is_open": True,
            "auto_reject_ranked": False,
        }

        mock_queue = QueueSchema.model_validate(queue_data)

        async def mock_get(model: Any, **kwargs: Any) -> Any:
            if model == Queue:
                return mock_queue
            mock_user = MagicMock()
            mock_user.id = 11111111
            admin_role = MagicMock()
            admin_role.name = "admin"
            mock_user.roles = [admin_role]
            return mock_user

        mock_db.get = AsyncMock(side_effect=mock_get)

        test_client = test_client_with_mocks(mock_db=mock_db)

        headers = {"Authorization": f"Bearer {admin_user_token}"}
        response = test_client.get(f"/api/v1/queues/{self.TEST_QUEUE_ID}", headers=headers)

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == self.TEST_QUEUE_ID
        assert data["auto_reject_ranked"] is False

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_queue_not_found(
        self, test_client_with_mocks: Any, admin_user_token: Any
    ) -> None:
        """Test GET /api/v1/queues/{id} returns 404 for non-existent queue."""
        from app.database.models import Queue

        mock_db = AsyncMock()

        async def mock_get(model: Any, **kwargs: Any) -> Any:
            if model == Queue:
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
        response = test_client.get("/api/v1/queues/999999", headers=headers)

        assert response.status_code == 404
        data = response.json()
        assert "not found" in data["detail"].lower()


# Unit tests
