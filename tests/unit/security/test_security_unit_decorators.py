"""
Unit tests for security decorators.

Tests the decorator logic and configuration behavior without full HTTP stack.
"""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.database.enums import RoleName
from app.exceptions import NotFound
from app.security.decorators import ownership_authorization, role_authorization


class TestRoleAuthorizationConfiguration:
    """Test role_authorization decorator behavior with different configurations."""

    @pytest.mark.asyncio
    async def test_decorator_marked_with_security_flag(self) -> None:
        """Test that decorator is properly marked for security introspection."""

        @role_authorization(RoleName.ADMIN)
        async def admin_endpoint(**kwargs: Any) -> dict[str, str]:
            return {"data": "success"}

        assert hasattr(admin_endpoint, "__security_authorization__")
        assert admin_endpoint.__security_authorization__ is True

    @pytest.mark.asyncio
    async def test_non_async_function_raises_error(self) -> None:
        """Test that non-async functions raise ValueError."""

        def sync_endpoint(**kwargs: Any) -> dict[str, str]:
            return {"data": "success"}

        func: Any = sync_endpoint

        with pytest.raises(ValueError, match="must be async"):
            role_authorization(RoleName.ADMIN)(func)

    @pytest.mark.asyncio
    async def test_mutually_exclusive_args_raises_error(self) -> None:
        """Test that required_roles and one_of together raise ValueError."""
        with pytest.raises(ValueError, match="mutually exclusive"):

            @role_authorization(RoleName.ADMIN, one_of=[RoleName.ADMIN])
            async def endpoint(**kwargs: Any) -> dict[str, str]:
                return {"data": "success"}

    @pytest.mark.asyncio
    async def test_missing_both_args_raises_error(self) -> None:
        """Test that missing both required_roles and one_of raises ValueError."""
        with pytest.raises(ValueError, match="Must provide either"):

            @role_authorization()
            async def endpoint(**kwargs: Any) -> dict[str, str]:
                return {"data": "success"}


class TestOwnershipAuthorizationConfiguration:
    """Test ownership_authorization decorator behavior."""

    @pytest.mark.asyncio
    async def test_decorator_marked_with_security_flag(self) -> None:
        """Test that decorator is properly marked for security introspection."""

        @ownership_authorization()
        async def endpoint(**kwargs: Any) -> tuple[dict[str, str], int]:
            return ({"data": "success"}, 200)

        assert hasattr(endpoint, "__security_authorization__")
        assert endpoint.__security_authorization__ is True

    @pytest.mark.asyncio
    async def test_non_async_function_raises_error(self) -> None:
        """Test that non-async functions raise ValueError."""

        def sync_endpoint(**kwargs: Any) -> tuple[dict[str, str], int]:
            return ({"data": "success"}, 200)

        func: Any = sync_endpoint

        with pytest.raises(ValueError, match="must be async"):
            ownership_authorization()(func)

    @pytest.mark.asyncio
    async def test_missing_resource_raises_not_found(self) -> None:
        """A missing resource is a 404, not an unresolvable owner error."""

        @ownership_authorization(resource_id_lookup="request_id", resource_model=MagicMock)
        async def endpoint(**kwargs: Any) -> tuple[dict[str, str], int]:
            return ({"data": "success"}, 200)

        db = AsyncMock()
        db.get = AsyncMock(return_value=None)

        fake_request = MagicMock()
        fake_request.state.db = db

        with (
            patch(
                "app.security.decorators.ownership_authorization.get_authenticated_user_id",
                return_value=2,
            ),
            patch(
                "app.security.decorators.ownership_authorization.is_admin",
                new=AsyncMock(return_value=False),
            ),
            patch.dict(
                "app.security.decorators.ownership_authorization.__dict__",
                {"request": fake_request},
            ),
        ):
            with pytest.raises(NotFound):
                await endpoint(request_id=1)


# Security-disabled behavior (role_authorization now runs its real DB-backed role
# check against a resolved dev identity instead of bypassing entirely) needs a live
# request context to resolve `request.state.db`, so it's covered as an integration
# test against the real stack in tests/integration/api/test_disabled_security.py
# rather than here.
