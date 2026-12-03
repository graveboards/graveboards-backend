from unittest.mock import AsyncMock, MagicMock

import pytest

from app.daemon.services.service.scheduled_channel import ChannelScheduledService


class _ChannelScheduledService(ChannelScheduledService):
    """Minimal channel-driven service for lifecycle tests."""

    LOGGER = MagicMock()
    CHANNEL = "test-channel"

    async def _execute_job(self, job_id: int) -> None:
        pass


class TestChannelScheduledService:
    """Test the Redis-backed scheduling layer."""

    def test_requires_channel(self) -> None:
        """Test that a subclass without a channel cannot be initialized."""

        class _NoChannel(ChannelScheduledService):
            LOGGER = MagicMock()

            async def _execute_job(self, job_id: int) -> None:
                pass

        with pytest.raises(TypeError, match="CHANNEL"):
            _NoChannel(MagicMock())

    def test_creates_pubsub_from_redis_client(self) -> None:
        """Test that the service owns a pub/sub connection."""
        rc = MagicMock()

        service = _ChannelScheduledService(rc)

        rc.pubsub.assert_called_once()
        assert service._rc is rc
        assert service._pubsub is rc.pubsub.return_value

    async def test_start_subscribes_and_registers_subscriber(self) -> None:
        """Test that startup loads the scheduler and subscribes to the channel."""
        service = _ChannelScheduledService(MagicMock())
        service._preload_jobs = AsyncMock()
        service.register_task = AsyncMock()
        service._pubsub = MagicMock()
        service._pubsub.subscribe = AsyncMock()

        await service._on_start()

        service._preload_jobs.assert_awaited_once()
        assert service.register_task.await_count == 2
        service.register_task.assert_any_await(
            "job_subscriber", service._job_subscriber, critical=True
        )
        service._pubsub.subscribe.assert_awaited_once_with("test-channel")

    async def test_stop_unsubscribes_and_stopped_closes(self) -> None:
        """Test that shutdown releases the pub/sub resources."""
        service = _ChannelScheduledService(MagicMock())
        service._pubsub = MagicMock()
        service._pubsub.unsubscribe = AsyncMock()
        service._pubsub.close = AsyncMock()

        await service._on_stop()
        await service._on_stopped()

        service._pubsub.unsubscribe.assert_awaited_once()
        service._pubsub.close.assert_awaited_once()

    async def test_default_job_instruction_is_none(self) -> None:
        """Test that channel messages use default scheduling unless overridden."""
        service = _ChannelScheduledService(MagicMock())

        assert await service._resolve_job_instruction(1) is None
