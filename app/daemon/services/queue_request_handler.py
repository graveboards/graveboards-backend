"""Queue request handler service for processing beatmap submission queues."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, ClassVar, override

from httpx import ConnectTimeout
from structlog.contextvars import bind_contextvars, clear_contextvars

from app.beatmaps import BeatmapManager
from app.database.crud.rules import RuleCRUD
from app.database.models import Request
from app.database.schemas import RequestSchema
from app.exceptions import JobAbortedError
from app.observability.logging import Logger, get_logger
from app.redis_client import TASK_RETENTION_SECONDS, ChannelName, Namespace
from app.redis_client.models import QueueRequestHandlerTask, QueueRequestValidationTask
from app.utils import aware_utcnow

from .decorators import auto_retry
from .service import ChannelScheduledService
from .service.job import JobLoadInstruction

if TYPE_CHECKING:
    from app.database import PostgresqlDB
    from app.redis_client import RedisClient

logger = get_logger(__name__)


class QueueRequestHandler(ChannelScheduledService):
    """Asynchronously offload posting requests to queues.

    This service handles processing requests before they are added to queues. This
    allows the beatmap manager to take as long as it needs to download and archive the
    beatmap attached to the request without blocking the API http exchange.

    When a request is posted to a queue, a handling job is sent that will be picked up
    by this service.
    """

    LOGGER: ClassVar[Logger] = get_logger(__name__, prefix="QueueRequestHandler")
    CHANNEL: ClassVar[str] = ChannelName.QUEUE_REQUEST_HANDLER_TASKS
    JOB_NAME: ClassVar[str] = "queue-request-handle"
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
    async def _resolve_job_instruction(self, record_id: int) -> JobLoadInstruction | None:
        return JobLoadInstruction(execution_time=aware_utcnow())

    @override
    @auto_retry(retry_exceptions=(ConnectTimeout,))
    async def _execute_job(self, record_id: int) -> None:
        """Post a request to a queue.

        Retrieves relevant beatmapset data from the osu! API, creates or updates the
        corresponding records, and posts the request to the queue.

        Args:
            record_id:
                Identifier of the queue request handler job.

        Raises:
        ------
            JobAbortedError: If the record does not exist.
        """
        hash_name = Namespace.QUEUE_REQUEST_HANDLER_TASK.hash_name(record_id)
        self.logger.debug(
            f"Executing QueueRequestHandler job {record_id}, looking up hash={hash_name}"
        )

        try:
            serialized_record = await self._rc.hgetall(hash_name)

            if not serialized_record:
                raise JobAbortedError(
                    f"QueueRequestHandlerTask with hashed ID '{record_id}' not found"
                )

            self.logger.debug(
                f"Found serialized record for {record_id}: keys={list(serialized_record.keys())}"
            )
            record = QueueRequestHandlerTask.deserialize(serialized_record)

            if record.http_request_id:
                bind_contextvars(request_id=record.http_request_id)

            self.logger.debug(
                f"Deserialized record: queue_id={record.queue_id}, beatmapset_id={record.beatmapset_id}, "
                f"user_id={record.user_id}"
            )

            try:
                bm = BeatmapManager(self._rc, self._db)
                self.logger.debug(f"Starting archive for beatmapset {record.beatmapset_id}")
                await bm.archive(record.beatmapset_id)
                self.logger.debug(f"Archive complete for beatmapset {record.beatmapset_id}")

                request_dict = RequestSchema.model_validate(record).model_dump(
                    exclude={
                        "user_profile",
                        "queue",
                        "beatmapset_snapshot",
                        "cancelled_by_requester",
                    }
                )
                self.logger.debug(f"Creating Request in DB with: {request_dict}")
                request = await self._db.add(Request, **request_dict)
                self.logger.debug(
                    f"Added request id={request.id} for beatmapset {request.beatmapset_id} to queue id={request.queue_id}"
                )

                await self._dispatch_validation_task(
                    request.id, record.queue_id, record.beatmapset_id, record.http_request_id
                )

                await self._rc.hset(hash_name, "completed_at", aware_utcnow().isoformat())
                await self._rc.expire(hash_name, TASK_RETENTION_SECONDS)
                self.logger.debug(f"Marked {hash_name} as completed_at")
            finally:
                if record.http_request_id:
                    clear_contextvars()
        except JobAbortedError:
            raise
        except Exception:
            self.logger.exception(f"Failed to execute QueueRequestHandler job {record_id}")
            await self._rc.hset(hash_name, "failed_at", aware_utcnow().isoformat())
            await self._rc.expire(hash_name, TASK_RETENTION_SECONDS)
            raise

    async def _dispatch_validation_task(
        self, request_id: int, queue_id: int, beatmapset_id: int, http_request_id: str = ""
    ) -> None:
        rules_snapshot = await self._snapshot_active_rules(queue_id)

        task = QueueRequestValidationTask(
            request_id=request_id,
            queue_id=queue_id,
            beatmapset_id=beatmapset_id,
            http_request_id=http_request_id,
            rules_snapshot=rules_snapshot,
        )
        task_hash_name = Namespace.QUEUE_REQUEST_HANDLER_TASK.hash_name(task.hashed_id)  # type: ignore[arg-type]
        await self._rc.hset(task_hash_name, mapping=task.serialize())
        await self._rc.publish(ChannelName.QUEUE_REQUEST_VALIDATION_TASKS.value, task.hashed_id)  # type: ignore[arg-type]

    async def _snapshot_active_rules(self, queue_id: int) -> str:
        crud = RuleCRUD()
        async with self._db.session() as session:
            rules = await crud.get_rules(queue_id, only_active=True, session=session)
        snapshot = [
            {
                "id": rule.id,
                "type": rule.type,
                "version": rule.version,
                "config": rule.config or {},
                "is_active": rule.is_active,
            }
            for rule in rules
        ]
        return json.dumps(snapshot)
