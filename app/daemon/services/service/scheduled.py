"""Scheduled job execution with concurrency control."""

from __future__ import annotations

import asyncio
import heapq
import time
from abc import ABC, abstractmethod
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, ClassVar

from app.exceptions import JobAbortedError
from app.observability.metrics.daemon import (
    daemon_active_jobs,
    daemon_job_duration_seconds,
    daemon_jobs_total,
    daemon_last_job_timestamp,
)
from app.utils import aware_utcnow

from .job import JobLoadInstruction
from .service import Service

if TYPE_CHECKING:
    from app.observability.logging import Logger

DEFAULT_JOB_CONCURRENCY = 5
DEFAULT_JOB_INTERVAL_HOURS = 24.0
DEFAULT_JOB_DISTRIBUTED_SPACING_SECONDS = 0.0


class ScheduledService(Service, ABC):
    """Base class for services with job scheduling.

    This class handles:
        - Job scheduling via priority heap
        - Automatic rescheduling
        - Concurrency limiting

    It is transport-agnostic: job sources and external dependencies belong in
    subclasses. Subclasses must define the ``LOGGER`` and optionally ``JOB_NAME``
    and ``_should_reschedule`` class variables.
    """

    LOGGER: ClassVar[Logger | None] = None
    JOB_NAME: ClassVar[str] = "job"
    _should_reschedule: ClassVar[bool] = True

    def __init__(
        self,
        *,
        job_concurrency: int = DEFAULT_JOB_CONCURRENCY,
        job_interval_hours: float = DEFAULT_JOB_INTERVAL_HOURS,
        job_distributed_spacing_seconds: float = DEFAULT_JOB_DISTRIBUTED_SPACING_SECONDS,
    ) -> None:
        """Initialize the service.

        Args:
            job_concurrency:
                Maximum number of job procedures allowed to run concurrently.
            job_interval_hours:
                Interval between successive job executions. After each one, the next
                execution time is scheduled based on this value.
            job_distributed_spacing_seconds:
                Amount of time to stagger scheduled jobs to reduce burst load when
                multiple workers are running.
        """
        super().__init__()

        self._job_semaphore = asyncio.Semaphore(job_concurrency)
        self._job_interval_hours = job_interval_hours
        self._job_distributed_spacing_seconds = job_distributed_spacing_seconds
        self._job_heap: list[tuple[datetime, int]] = []
        self._active_job_ids: set[int] = set()
        self._job_condition = asyncio.Condition()

    async def _on_start(self) -> None:
        """Set up the service.

        Preloads scheduled jobs and registers the scheduler task.
        """
        await self._preload_jobs()
        await self.register_task("job_scheduler", self._job_scheduler, critical=True)

    async def _on_stop(self) -> None:
        """Notify tasks to stop."""
        async with self._job_condition:
            self._job_condition.notify_all()

    async def _job_scheduler(self) -> None:
        """Continuously schedule and execute jobs.

        Waits for jobs to become available in the priority queue and spawns
        asynchronous workers to handle them.
        """
        while not self._stop_event.is_set():
            async with self._job_condition:
                while not self._job_heap and not self._stop_event.is_set():
                    await self._job_condition.wait()

                if self._stop_event.is_set():
                    break

                execution_time, job_id = heapq.heappop(self._job_heap)

            self.logger.debug(
                f"Scheduled job popped: {job_id=}, execution_time={execution_time}, "
                f"active_count={len(self._active_job_ids)}, heap_size={len(self._job_heap)}"
            )

            if job_id in self._active_job_ids:
                self.logger.debug(f"Skipping job {job_id}: already in _active_job_ids")
                continue

            self._active_job_ids.add(job_id)
            self.logger.debug(f"Spawning job handler for {job_id}")
            self.create_ephemeral_task(
                self._handle_job(job_id, execution_time), name=f"{self.JOB_NAME}-{job_id}"
            )

    async def _preload_jobs(self) -> None:
        """Load jobs into the scheduler at startup.

        Subclasses can override this to provide implementation.
        """

    async def _load_job(
        self, job_id: int, *, instruction: JobLoadInstruction | None = None
    ) -> None:
        """Schedule a job for future execution.

        The job is inserted into the scheduler's priority queue according to the
        provided ``JobLoadInstruction``.

        Scheduling rules:

        If ``instruction`` is ``None``:
            The job is appended to the end of the current queue.
        If ``instruction.skip`` is ``True``:
            The job is not scheduled.
        If ``instruction.execution_time`` is set:
            The job is scheduled accordingly.
        If ``instruction.last_execution`` is None:
            The job is scheduled for immediate execution.
        Otherwise:
            The next execution time is computed as ``last_execution`` +
            ``interval_hours`` where ``interval_hours`` defaults to the scheduler's
            configured interval if not provided in ``instruction``.

        Args:
            job_id:
                Unique identifier for the job.
            instruction:
                Optional object controlling scheduling behavior.

        Raises:
        ------
            TypeError: If the ``instruction`` value is invalid.
        """
        if instruction is None:
            execution_time = self._get_latest_execution_time() + timedelta(microseconds=1)
        else:
            if not isinstance(instruction, JobLoadInstruction):
                raise TypeError(
                    f"Arg 'instruction' must be None or {JobLoadInstruction.__name__}, got {type(instruction).__name__}"
                )

            if instruction.skip:
                return

            if instruction.execution_time is not None:
                execution_time = instruction.execution_time
            elif instruction.last_execution is None:
                execution_time = aware_utcnow()
            else:
                interval = instruction.interval_hours or self._job_interval_hours
                execution_time = instruction.last_execution.replace(tzinfo=UTC) + timedelta(
                    hours=interval
                )

        heapq.heappush(self._job_heap, (execution_time, job_id))

    async def _handle_job(self, job_id: int, execution_time: datetime) -> None:
        """Execute a scheduled job.

        Waits until the scheduled execution time, executes the job, and reschedules it
        unless it raised :class:`JobAbortedError` or the service is one-off.

        Args:
            job_id:
                Identifier of the job.
            execution_time:
                When the job should execute.
        """
        delay = (execution_time - aware_utcnow()).total_seconds()

        self.logger.debug(
            f"Starting job handler for {job_id}: execution_time={execution_time}, "
            f"delay={delay:.3f}s, should_reschedule={self._should_reschedule}"
        )

        if delay > 0:
            self.logger.debug(f"Sleeping {delay:.3f}s for job {job_id}")
            await asyncio.sleep(delay)

        service_name = self.__class__.__name__
        start = time.perf_counter()
        reschedule = self._should_reschedule
        daemon_active_jobs.labels(service=service_name).inc()

        try:
            self.logger.debug(f"Executing job {job_id}")
            async with self._job_semaphore:
                await self._execute_job(job_id)
        except JobAbortedError as exc:
            # Retrying cannot succeed, so the job is dropped rather than failed.
            reschedule = False
            self.logger.warning(f"{service_name} aborted {job_id=}: {exc}")
            daemon_jobs_total.labels(service=service_name, status="aborted").inc()
        except Exception as exc:
            duration = time.perf_counter() - start
            self.logger.exception(
                f"{self.__class__.__name__}.{self._execute_job.__name__} failed for {job_id=}"
            )
            daemon_jobs_total.labels(service=service_name, status="failure").inc()
            daemon_job_duration_seconds.labels(service=service_name).observe(duration)
            await self._safe_hook(self._on_job_error, job_id, exc)
        else:
            duration = time.perf_counter() - start
            self.logger.debug(f"Job {job_id} completed successfully in {duration:.3f}s")
            daemon_jobs_total.labels(service=service_name, status="success").inc()
            daemon_job_duration_seconds.labels(service=service_name).observe(duration)
            daemon_last_job_timestamp.labels(service=service_name).set(time.time())
            await self._safe_hook(self._on_job_success, job_id)
        finally:
            daemon_active_jobs.labels(service=service_name).dec()

        self.logger.debug(
            f"Job {job_id} finished: should_reschedule={reschedule}, "
            f"active_before={len(self._active_job_ids)}"
        )

        if reschedule:
            next_execution_time = aware_utcnow() + timedelta(
                hours=self._get_reschedule_delay_hours(job_id)
            )

            async with self._job_condition:
                heapq.heappush(self._job_heap, (next_execution_time, job_id))
                self._active_job_ids.discard(job_id)
                self.logger.debug(
                    f"Rescheduled job {job_id} for {next_execution_time}, "
                    f"active_after={len(self._active_job_ids)}"
                )
                await self._safe_hook(self._on_job_finish, job_id)
                self._job_condition.notify()
        else:
            self._active_job_ids.discard(job_id)
            self.logger.debug(
                f"Did not reschedule job {job_id} (one-off), discarded from active, "
                f"active_after={len(self._active_job_ids)}"
            )

    async def _on_job_success(self, job_id: int) -> None:
        """Execute after a job has completed successfully.

        Subclasses can override this to perform post-success work.

        Args:
            job_id:
                Identifier of the job.
        """

    async def _on_job_error(self, job_id: int, exc: Exception) -> None:
        """Execute after a job failed due to an exception.

        ``_handle_job`` already logs the failure with a full traceback, so this default
        is a no-op. Subclasses can override it to perform alerting, metrics, or other
        error handling.

        Args:
            job_id:
                Identifier of the job.
            exc:
                Exception that was raised from the job.
        """

    async def _on_job_finish(self, job_id: int) -> None:
        """Execute after a job has finished.

        Subclasses can override this to perform cleanup work.

        Args:
            job_id:
                Identifier of the job.
        """

    @abstractmethod
    async def _execute_job(self, job_id: int) -> None:
        """Perform the scheduled job procedure.

        Subclasses must override this to provide implementation

        Args:
            job_id:
                Identifier of the job.
        """
        ...

    def _get_reschedule_delay_hours(self, _job_id: int) -> float:
        """Return the delay before the next execution of a job.

        Subclasses can override this to retry a specific job sooner than the
        service's normal interval.
        """
        return self._job_interval_hours

    def _get_latest_execution_time(self) -> datetime:
        if not self._job_heap:
            return aware_utcnow()

        return max(self._job_heap, key=lambda x: x[0])[0]
