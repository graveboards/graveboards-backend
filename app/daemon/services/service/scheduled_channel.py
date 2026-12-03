"""Scheduled service backed by a Redis pub/sub channel."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from .scheduled import (
    DEFAULT_JOB_CONCURRENCY,
    DEFAULT_JOB_DISTRIBUTED_SPACING_SECONDS,
    DEFAULT_JOB_INTERVAL_HOURS,
    ScheduledService,
)

if TYPE_CHECKING:
    from app.observability.logging import Logger
    from app.redis_client import RedisClient

    from .job import JobLoadInstruction


class ChannelScheduledService(ScheduledService):
    """Base class for scheduled services driven by a Redis pub/sub channel.

    Adds channel subscription and per-message job resolution to
    :class:`ScheduledService`. Subclasses must define ``LOGGER`` and ``CHANNEL``.
    """

    LOGGER: ClassVar[Logger | None] = None
    CHANNEL: ClassVar[str | None] = None

    def __init__(
        self,
        rc: RedisClient,
        *,
        job_concurrency: int = DEFAULT_JOB_CONCURRENCY,
        job_interval_hours: float = DEFAULT_JOB_INTERVAL_HOURS,
        job_distributed_spacing_seconds: float = DEFAULT_JOB_DISTRIBUTED_SPACING_SECONDS,
    ) -> None:
        """Initialize the service.

        Args:
            rc:
                Redis client used for pub/sub coordination and distributed
                synchronization.
            job_concurrency:
                Maximum number of job procedures allowed to run concurrently.
            job_interval_hours:
                Interval between successive job executions. After each one, the next
                execution time is scheduled based on this value.
            job_distributed_spacing_seconds:
                Amount of time to stagger scheduled jobs to reduce burst load when
                multiple workers are running.
        """
        super().__init__(
            job_concurrency=job_concurrency,
            job_interval_hours=job_interval_hours,
            job_distributed_spacing_seconds=job_distributed_spacing_seconds,
        )

        if self.CHANNEL is None:
            raise TypeError("Subclasses must define the CHANNEL class variable")

        self._rc = rc
        self._pubsub = rc.pubsub()

    async def _on_start(self) -> None:
        """Set up the service and subscribe to the job channel."""
        await super()._on_start()
        await self.register_task("job_subscriber", self._job_subscriber, critical=True)
        assert self.CHANNEL is not None
        await self._pubsub.subscribe(self.CHANNEL)

    async def _on_stop(self) -> None:
        """Unsubscribe and notify tasks to stop."""
        await self._pubsub.unsubscribe()
        await super()._on_stop()

    async def _on_stopped(self) -> None:
        """Perform final cleanup."""
        await self._pubsub.close()
        await super()._on_stopped()

    async def _job_subscriber(self) -> None:
        """Listen for and load new jobs via Redis pub/sub."""
        async for message in self._pubsub.listen():
            if self._stop_event.is_set():
                break

            if message["type"] != "message" or message["channel"] != self.CHANNEL:
                continue

            job_id = int(message["data"])

            try:
                instruction = await self._resolve_job_instruction(job_id)
            except Exception:
                self.logger.exception(
                    f"{self.__class__.__name__}.{self._resolve_job_instruction.__name__} "
                    f"raised for {job_id=}"
                )
                continue

            self.logger.debug(
                f"Received pub/sub message on {self.CHANNEL}: job_id={job_id}, "
                f"instruction={instruction}, heap_size_before={len(self._job_heap)}"
            )
            async with self._job_condition:
                await self._load_job(job_id, instruction=instruction)
                self.logger.debug(
                    f"Loaded job: {job_id}, heap_size_after={len(self._job_heap)}, "
                    f"active_count={len(self._active_job_ids)}"
                )
                self._job_condition.notify()

    async def _resolve_job_instruction(self, job_id: int) -> JobLoadInstruction | None:
        """Execute before the job is loaded to provide instruction.

        Subclasses can override to configure scheduling behavior of new jobs on a
        case-by-case basis as they arrive from the subscriber.
        """
