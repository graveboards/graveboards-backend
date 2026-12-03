"""Periodic sweep that rejects requests whose beatmapset is already ranked."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import TYPE_CHECKING, ClassVar, override

from httpx import ConnectTimeout, HTTPStatusError, ReadTimeout
from sqlalchemy import select, update

from app.database.enums import RequestStatus
from app.database.models import Queue, Request
from app.exceptions import RedisLockTimeoutError
from app.observability.logging import Logger, get_logger
from app.osu_api import OsuAPIClient
from app.osu_api.enums import RankedInt
from app.redis_client import Namespace
from app.utils import aware_utcnow

from .decorators import auto_retry
from .service import ScheduledService
from .service.job import JobLoadInstruction

if TYPE_CHECKING:
    from app.database import PostgresqlDB
    from app.redis_client import RedisClient

DEFAULT_SWEEP_INTERVAL_HOURS = 6.0
DEFAULT_LOCK_RETRY_HOURS = 5 / 60

_SWEEP_JOB_ID = 0  # global sweep, not backed by a task record
_LOCK_EXPIRY_SECONDS = 3600
_LAST_RUN_KEY = Namespace.RANKED_MAP_SWEEPER_LAST_RUN.value
_SWEEP_LOCK_KEY = Namespace.LOCK.hash_name("ranked_map_sweeper")
_FINAL_RANKED_STATUSES = frozenset(
    {
        RankedInt.RANKED,
        RankedInt.APPROVED,
        RankedInt.LOVED,
    }
)


class RankedMapSweeper(ScheduledService):
    """Reject pending requests when their beatmapset is already ranked on osu!.

    The sweep runs on a fixed interval. Only requests in queues with
    ``auto_reject_ranked`` enabled are considered, and only requests still in
    ``PENDING`` status are updated.
    """

    LOGGER: ClassVar[Logger] = get_logger(__name__, prefix="RankedMapSweeper")
    JOB_NAME: ClassVar[str] = "ranked-map-sweep"

    def __init__(
        self,
        rc: RedisClient,
        db: PostgresqlDB,
        *,
        interval_hours: float = DEFAULT_SWEEP_INTERVAL_HOURS,
    ) -> None:
        """Initialize the service.

        Args:
            rc:
                Redis client used for the distributed sweep lock and last-run
                timestamp.
            db:
                PostgreSQL database interface used for request persistence.
            interval_hours:
                Interval between successive sweeps.
        """
        super().__init__(job_concurrency=1, job_interval_hours=interval_hours)
        self._rc = rc
        self._db = db
        self._lock_contended = False

    @override
    async def _preload_jobs(self) -> None:
        """Schedule the next sweep based on the last successful run."""
        last_run = await self._get_last_run()
        instruction = (
            JobLoadInstruction(last_execution=last_run)
            if last_run is not None
            else JobLoadInstruction(execution_time=aware_utcnow())
        )
        await self._load_job(_SWEEP_JOB_ID, instruction=instruction)

    @override
    @auto_retry(retry_exceptions=(ConnectTimeout,))
    async def _execute_job(self, _job_id: int) -> None:
        """Run one sweep under a distributed lock."""
        self._lock_contended = False

        try:
            async with self._rc.lock_ctx(
                _SWEEP_LOCK_KEY,
                expiry=_LOCK_EXPIRY_SECONDS,
                timeout=0.1,
            ):
                await self._sweep()
                await self._rc.set(_LAST_RUN_KEY, aware_utcnow().isoformat())
        except RedisLockTimeoutError:
            self._lock_contended = True
            self.logger.info("Skipping ranked map sweep: another instance holds the lock")

    @override
    def _get_reschedule_delay_hours(self, _job_id: int) -> float:
        """Retry soon after lock contention instead of waiting a full interval."""
        if self._lock_contended:
            return DEFAULT_LOCK_RETRY_HOURS
        return super()._get_reschedule_delay_hours(_job_id)

    async def _sweep(self) -> None:
        """Check pending beatmapsets and reject the ones that are already ranked."""
        pending_requests = await self._get_pending_requests()

        if not pending_requests:
            self.logger.debug("Ranked map sweep: no pending requests in enabled queues")
            return

        requests_by_beatmapset: dict[int, list[int]] = defaultdict(list)
        for request_id, beatmapset_id in pending_requests:
            requests_by_beatmapset[beatmapset_id].append(request_id)

        checked = 0
        rejected = 0

        async with OsuAPIClient(self._rc) as osu_client:
            for beatmapset_id, request_ids in requests_by_beatmapset.items():
                checked += 1
                try:
                    beatmapset = await osu_client.get_beatmapset(beatmapset_id)
                except HTTPStatusError as exc:
                    log = (
                        self.logger.debug
                        if exc.response.status_code == 404
                        else self.logger.warning
                    )
                    log(
                        f"Ranked map sweep: osu! returned {exc.response.status_code} "
                        f"for beatmapset {beatmapset_id}; skipping"
                    )
                    continue
                except ReadTimeout as exc:
                    self.logger.warning(
                        f"Ranked map sweep: timed out fetching beatmapset {beatmapset_id}: {exc}"
                    )
                    continue

                ranked = beatmapset.get("ranked")
                if ranked is None or int(ranked) not in _FINAL_RANKED_STATUSES:
                    continue

                status = beatmapset.get("status", "unknown")
                reason = (
                    "Automatically rejected: beatmapset is already ranked on osu! "
                    f"(status: {status})."
                )
                batch_rejected = await self._reject_requests(request_ids, reason)
                rejected += batch_rejected
                self.logger.info(
                    f"Ranked map sweep: rejected {batch_rejected} pending request(s) "
                    f"for beatmapset {beatmapset_id} (status={status})"
                )

        self.logger.info(
            f"Ranked map sweep complete: checked={checked} beatmapsets, "
            f"rejected={rejected} requests"
        )

    async def _get_pending_requests(self) -> list[tuple[int, int]]:
        """Return ``(request_id, beatmapset_id)`` for eligible pending requests."""
        stmt = (
            select(Request.id, Request.beatmapset_id)
            .join(Queue, Queue.id == Request.queue_id)
            .where(
                Request.status == RequestStatus.PENDING,
                Queue.auto_reject_ranked.is_(True),
            )
            .order_by(Request.beatmapset_id, Request.id)
        )

        async with self._db.session() as session:
            rows = (await session.execute(stmt)).all()

        return [(request_id, beatmapset_id) for request_id, beatmapset_id in rows]

    async def _reject_requests(self, request_ids: list[int], reason: str) -> int:
        """Reject requests that are still pending; return the number updated."""
        stmt = (
            update(Request)
            .where(
                Request.id.in_(request_ids),
                Request.status == RequestStatus.PENDING,
            )
            .values(
                status=RequestStatus.REJECTED,
                rejection_reason=reason,
                updated_at=aware_utcnow(),
            )
        )

        async with self._db.session() as session:
            result = await session.execute(stmt)

        return int(result.rowcount or 0)

    async def _get_last_run(self) -> datetime | None:
        """Read the last successful sweep time from Redis."""
        raw = await self._rc.get(_LAST_RUN_KEY)
        if raw is None:
            return None

        if isinstance(raw, bytes):
            raw = raw.decode()

        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            self.logger.warning(f"Ignoring invalid last-run timestamp: {raw!r}")
            return None
