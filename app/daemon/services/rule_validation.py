"""Rule validation service for queue requests."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar, override

from httpx import ConnectTimeout
from structlog.contextvars import bind_contextvars, clear_contextvars

from app.database.enums import RequestStatus
from app.database.models import QueueRule, Request
from app.database.request_status import transition_requests
from app.database.rules.context import ExecutionContext, parse_osu_beatmapset
from app.database.rules.engine.phase2_runner import Phase2Runner
from app.database.rules.exceptions import RetryableValidationError
from app.database.rules.registry import effective_rule_tier
from app.database.rules.validators.metadata import (
    BeatmapStatsProvider,
    CreatorIdentityProvider,
    DurationProvider,
    SongIdentityProvider,
)
from app.exceptions import JobAbortedError
from app.observability.logging import Logger, get_logger
from app.osu_api.client import OsuAPIClient
from app.redis_client import TASK_RETENTION_SECONDS, ChannelName, Namespace
from app.redis_client.models import QueueRequestValidationTask
from app.utils import aware_utcnow

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.database import PostgresqlDB
    from app.redis_client import RedisClient

from .decorators import auto_retry
from .service import ChannelScheduledService
from .service.job import JobLoadInstruction

logger = get_logger(__name__)

_METADATA_PROVIDERS = {
    "song_identity": SongIdentityProvider,
    "beatmap_stats": BeatmapStatsProvider,
    "creator_identity": CreatorIdentityProvider,
    "duration": DurationProvider,
}


class RuleValidationService(ChannelScheduledService):
    """Processes Tier 3 rule validations asynchronously.

    This service listens for validation tasks published to Redis and runs
    Tier 3 validators (osu! API backed) against the associated request.
    If a validator rejects the request, the request status is updated to
    REJECTED and the rejection reason is stored.
    """

    LOGGER: ClassVar[Logger] = get_logger(__name__, prefix="RuleValidationService")
    CHANNEL: ClassVar[str] = ChannelName.QUEUE_REQUEST_VALIDATION_TASKS
    JOB_NAME: ClassVar[str] = "rule-validation"
    _should_reschedule: ClassVar[bool] = False

    def __init__(self, rc: RedisClient, db: PostgresqlDB) -> None:
        """Initialize the service.

        Args:
            rc:
                Redis client used for pub/sub coordination.
            db:
                PostgreSQL database interface used for request persistence.
        """
        super().__init__(rc)
        self._db = db

    @override
    async def _resolve_job_instruction(self, job_id: int) -> JobLoadInstruction | None:
        return JobLoadInstruction(execution_time=aware_utcnow())

    @override
    @auto_retry(retry_exceptions=(ConnectTimeout, RetryableValidationError))
    async def _execute_job(self, record_id: int) -> None:
        hash_name = Namespace.QUEUE_REQUEST_HANDLER_TASK.hash_name(record_id)
        self.logger.debug(f"Executing RuleValidation job {record_id}, looking up hash={hash_name}")

        try:
            serialized_record = await self._rc.hgetall(hash_name)

            if not serialized_record:
                raise JobAbortedError(
                    f"QueueRequestValidationTask with hashed ID '{record_id}' not found"
                )

            self.logger.debug(
                f"Found serialized validation record for {record_id}: keys={list(serialized_record.keys())}"
            )
            record = QueueRequestValidationTask.deserialize(serialized_record)

            if record.http_request_id:
                bind_contextvars(request_id=record.http_request_id)

            self.logger.debug(
                f"Deserialized validation record: request_id={record.request_id}, "
                f"queue_id={record.queue_id}, beatmapset_id={record.beatmapset_id}"
            )

            try:
                async with OsuAPIClient(self._rc) as osu_client:
                    self.logger.debug(f"Running validation for request {record.request_id}")
                    await self._run_validation(
                        request_id=record.request_id,
                        queue_id=record.queue_id,
                        beatmapset_id=record.beatmapset_id,
                        osu_client=osu_client,
                        rules_snapshot=record.rules_snapshot,
                    )
                    self.logger.debug(f"Validation complete for request {record.request_id}")

                await self._rc.hset(hash_name, "completed_at", aware_utcnow().isoformat())
                await self._rc.expire(hash_name, TASK_RETENTION_SECONDS)
                self.logger.debug(f"Marked {hash_name} as completed_at")
            finally:
                if record.http_request_id:
                    clear_contextvars()
        except JobAbortedError:
            raise
        except Exception:
            self.logger.exception(f"Failed to execute RuleValidation job {record_id}")
            await self._rc.hset(hash_name, "failed_at", aware_utcnow().isoformat())
            await self._rc.expire(hash_name, TASK_RETENTION_SECONDS)
            raise

    async def _run_validation(
        self,
        request_id: int,
        queue_id: int,
        beatmapset_id: int,
        osu_client: OsuAPIClient,
        rules_snapshot: str = "",
    ) -> None:
        snapshot_rules = self._rules_from_snapshot(rules_snapshot)

        async with self._db.session() as session:
            request = await self._db.get(Request, id=request_id, session=session)

            if not request:
                logger.warning(f"Request {request_id} not found for validation")
                return

            if snapshot_rules is not None:
                rules = snapshot_rules
            else:
                rules = await self._get_active_rules(queue_id, session)
            user_id = request.user_id

        phase2_rules = [r for r in rules if effective_rule_tier(r.type, r.config or {}) == 3]

        if not phase2_rules:
            return

        try:
            beatmapset_dict = await osu_client.get_beatmapset(beatmapset_id)
        except Exception:
            logger.warning(
                f"Failed to fetch beatmapset {beatmapset_id} for request {request_id} validation"
            )
            return

        beatmapset_obj, beatmaps = parse_osu_beatmapset(beatmapset_dict)

        context = ExecutionContext(
            queue_id=queue_id,
            user_id=user_id,
            beatmapset=beatmapset_obj,
            beatmaps=beatmaps,
            osu_client=osu_client,
            db=self._db,
            redis=self._rc,
            session=session,
            metadata_providers=_METADATA_PROVIDERS,
        )

        runner = Phase2Runner()
        # A RetryableValidationError propagates out (not marked completed).
        rejected = await runner.run(phase2_rules, context)

        if rejected:
            rejection_reason = f"Rejected by rule engine: {', '.join(rejected)}"
            # Only a request nobody has acted on yet; a status set by hand stands.
            async with self._db.session() as session:
                changed = await transition_requests(
                    session,
                    [request_id],
                    from_status=RequestStatus.PENDING,
                    to_status=RequestStatus.REJECTED,
                    actor_user_id=None,
                    rejection_reason=rejection_reason,
                )

            if changed:
                logger.info(f"Request {request_id} rejected by Phase 2 validators: {rejected}")

    async def _get_active_rules(
        self, queue_id: int, session: AsyncSession | None
    ) -> list[QueueRule]:
        from app.database.crud.rules import RuleCRUD

        crud = RuleCRUD()
        return await crud.get_rules(queue_id, only_active=True, session=session)

    @staticmethod
    def _rules_from_snapshot(rules_snapshot: str) -> list[Any] | None:
        """Reconstruct rule objects from the submission-time snapshot.

        Returns ``None`` when the task has no snapshot (legacy tasks), so the caller
        falls back to execution-time rules. Reconstructed rules are lightweight
        stand-ins exposing the attributes the runners read (type/version/config/
        is_active/id).
        """
        if not rules_snapshot:
            return None

        try:
            data = json.loads(rules_snapshot)
        except ValueError, TypeError:
            logger.warning("Could not parse rules snapshot; falling back to live rules")
            return None

        return [
            SimpleNamespace(
                id=item.get("id"),
                type=item["type"],
                version=item.get("version", "1.0"),
                config=item.get("config") or {},
                is_active=item.get("is_active", True),
            )
            for item in data
        ]
