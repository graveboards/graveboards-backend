"""Unit tests for the fixed-window limiter."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.exceptions import TooManyRequests
from app.redis_client.rc import RedisClient
from app.redis_client.window import enforce_window


class TestEnforceWindow:
    """Test the atomic fixed-window limiter."""

    @pytest.fixture
    def mock_rc(self) -> MagicMock:
        rc = MagicMock(spec=RedisClient)
        rc.eval = AsyncMock(return_value=(1, 60))
        return rc

    @pytest.mark.asyncio
    async def test_allows_below_limit(self, mock_rc: MagicMock) -> None:
        mock_rc.eval.return_value = (3, 42)

        await enforce_window(
            mock_rc,
            namespace="test",
            identity="42",
            max_requests=3,
            window=60,
            endpoint="test",
        )

        mock_rc.eval.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_blocks_over_limit_with_retry_after(self, mock_rc: MagicMock) -> None:
        mock_rc.eval.return_value = (4, 42)

        with pytest.raises(TooManyRequests) as exc:
            await enforce_window(
                mock_rc,
                namespace="test",
                identity="42",
                max_requests=3,
                window=60,
                endpoint="test",
            )

        assert exc.value.headers == {"Retry-After": "42"}

    @pytest.mark.asyncio
    async def test_key_includes_namespace_identity_and_bucket(self, mock_rc: MagicMock) -> None:
        with patch("app.redis_client.window.time.time", return_value=120):
            await enforce_window(
                mock_rc,
                namespace="test",
                identity="42",
                max_requests=3,
                window=60,
                endpoint="test",
            )

        key = mock_rc.eval.call_args[0][2]
        assert key == "test:42:2"

    @pytest.mark.asyncio
    async def test_lost_expiry_only_affects_current_bucket(self, mock_rc: MagicMock) -> None:
        mock_rc.eval.return_value = (4, -1)
        with patch("app.redis_client.window.time.time", return_value=120):
            with pytest.raises(TooManyRequests) as exc:
                await enforce_window(
                    mock_rc,
                    namespace="test",
                    identity="42",
                    max_requests=3,
                    window=60,
                    endpoint="test",
                )

        assert exc.value.headers == {"Retry-After": "60"}

        mock_rc.eval.return_value = (1, 60)
        with patch("app.redis_client.window.time.time", return_value=180):
            await enforce_window(
                mock_rc,
                namespace="test",
                identity="42",
                max_requests=3,
                window=60,
                endpoint="test",
            )
