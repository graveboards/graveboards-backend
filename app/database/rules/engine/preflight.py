"""Read-only preflight eligibility checks for queue requests."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from connexion.exceptions import Forbidden

from app.config import PREFLIGHT_CHECK_NEVER_RANKED
from app.database.crud.rules import RuleCRUD
from app.database.models import Queue, Request
from app.database.queue_access import can_read_queue
from app.database.request_status import RANKED_BEATMAPSET_STATUSES
from app.database.rules.context import ExecutionContext, parse_osu_beatmapset
from app.database.rules.engine.evaluator import build_rule_node
from app.database.rules.exceptions import RuleViolationError
from app.database.rules.registry import get_validator
from app.database.rules.validators.metadata import (
    BeatmapStatsProvider,
    CreatorIdentityProvider,
    DurationProvider,
    SongIdentityProvider,
)
from app.osu_api import OsuAPIClient
from app.redis_client import Namespace
from app.redis_client.models import QueueRequestHandlerTask

if TYPE_CHECKING:
    from app.database import PostgresqlDB
    from app.database.models import QueueRule
    from app.redis_client import RedisClient

logger = logging.getLogger(__name__)

__all__ = ["check_request_eligibility"]

_METADATA_PROVIDERS = {
    "song_identity": SongIdentityProvider,
    "beatmap_stats": BeatmapStatsProvider,
    "creator_identity": CreatorIdentityProvider,
    "duration": DurationProvider,
}

_DEFERRED_RULE_TYPES = frozenset({"never_ranked"})
_HIDDEN_RULE_REASON = "You are not eligible to submit to this queue."


def _contains_rule_type(rule_type: str, config: dict[str, Any], targets: frozenset[str]) -> bool:
    if rule_type in targets:
        return True
    if rule_type == "composite":
        for child in config.get("rules") or ():
            if isinstance(child, dict) and _contains_rule_type(
                str(child.get("type", "")),
                child.get("config") or {},
                targets,
            ):
                return True
    return False


def _is_version_supported(rule: QueueRule) -> bool:
    validator_cls = get_validator(rule.type)
    if validator_cls is None:
        return True
    return rule.version in validator_cls.supported_versions


async def _has_pending_task(rc: RedisClient, queue_id: int, beatmapset_id: int) -> bool:
    task_hashed_id = hash((queue_id, beatmapset_id)) & 0x7FFFFFFFFFFFFFFF
    task_hash_name = Namespace.QUEUE_REQUEST_HANDLER_TASK.hash_name(task_hashed_id)
    if not await rc.exists(task_hash_name):
        return False
    serialized = await rc.hgetall(task_hash_name)
    if not serialized:
        return False
    try:
        existing_task = QueueRequestHandlerTask.deserialize(serialized)
    except Exception:
        return False
    return existing_task.failed_at is None and existing_task.completed_at is None


async def _evaluate_single_rule(
    rule: QueueRule,
    context: ExecutionContext,
    *,
    check_never_ranked: bool,
) -> tuple[str, str | None]:
    """Return ``(status, message)`` where status is ``pass``, ``fail``, or ``deferred``."""
    config = rule.config or {}

    if not check_never_ranked and _contains_rule_type(rule.type, config, _DEFERRED_RULE_TYPES):
        return "deferred", "Checked after you submit"

    rule_node = build_rule_node({"type": rule.type, "config": config})
    context.last_violation = None
    try:
        passed = await rule_node.evaluate(context)
        if passed:
            return "pass", None
        if isinstance(context.last_violation, RuleViolationError):
            return "fail", context.last_violation.detail
        return "fail", f"Rule '{rule.type}' did not pass"
    except RuleViolationError as exc:
        return "fail", exc.detail
    except Forbidden as exc:
        return "fail", str(exc.detail) if exc.detail else _HIDDEN_RULE_REASON
    except Exception:
        logger.warning("Preflight evaluation failed for rule '%s' (id=%s)", rule.type, rule.id)
        return "deferred", "Checked when you submit"


async def check_request_eligibility(
    beatmapset_dict: dict[str, Any],
    queue_ids: list[int],
    *,
    caller_user_id: int,
    db: PostgresqlDB,
    rc: RedisClient,
    check_never_ranked: bool | None = None,
) -> dict[str, Any]:
    """Evaluate request eligibility across queues without mutating DB or rule-quota state."""
    run_never_ranked = (
        PREFLIGHT_CHECK_NEVER_RANKED if check_never_ranked is None else check_never_ranked
    )
    beatmapset_obj, beatmaps = parse_osu_beatmapset(beatmapset_dict)

    beatmapset_eligible = beatmapset_obj.status not in RANKED_BEATMAPSET_STATUSES
    beatmapset_reason = (
        None
        if beatmapset_eligible
        else f"The beatmapset is already {beatmapset_obj.status} on osu!"
    )

    unique_queue_ids = list(dict.fromkeys(queue_ids))
    rule_crud = RuleCRUD()
    queue_results: list[dict[str, Any]] = []

    osu_client_cm = OsuAPIClient(rc) if run_never_ranked else None
    osu_client = await osu_client_cm.__aenter__() if osu_client_cm is not None else None

    try:
        for queue_id in unique_queue_ids:
            queue = await db.get(Queue, id=queue_id)
            if not queue or not await can_read_queue(db, queue, caller_user_id):
                queue_results.append(
                    {
                        "queue_id": queue_id,
                        "eligible": False,
                        "reason": f"Queue {queue_id} was not found.",
                        "rules": [],
                    }
                )
                continue

            if not queue.is_open:
                queue_results.append(
                    {
                        "queue_id": queue_id,
                        "eligible": False,
                        "reason": f"The queue '{queue.name}' is closed.",
                        "rules": [],
                    }
                )
                continue

            duplicate_reason: str | None = None
            if await db.get(Request, beatmapset_id=beatmapset_obj.id, queue_id=queue_id):
                duplicate_reason = f"This beatmapset has already been requested in '{queue.name}'."
            elif await _has_pending_task(rc, queue_id, beatmapset_obj.id):
                duplicate_reason = (
                    f"A request for this beatmapset in '{queue.name}' is already being processed."
                )

            public_rules: list[dict[str, Any]] = []
            first_public_failure: str | None = None
            hidden_blocked = False

            async with db.session() as session:
                active_rules = await rule_crud.get_rules(
                    queue_id, only_active=True, session=session
                )
                context = ExecutionContext(
                    queue_id=queue_id,
                    user_id=caller_user_id,
                    beatmapset=beatmapset_obj,
                    beatmaps=beatmaps,
                    db=db,
                    redis=rc,
                    osu_client=osu_client,
                    session=session,
                    metadata_providers=_METADATA_PROVIDERS,
                )

                for rule in active_rules:
                    if not _is_version_supported(rule):
                        continue

                    status, message = await _evaluate_single_rule(
                        rule, context, check_never_ranked=run_never_ranked
                    )

                    if rule.is_public:
                        public_rules.append(
                            {
                                "rule_id": rule.id,
                                "type": rule.type,
                                "status": status,
                                "message": message,
                            }
                        )
                        if status == "fail" and first_public_failure is None:
                            first_public_failure = message or "A queue rule did not pass."
                    elif status == "fail":
                        hidden_blocked = True

            reason = (
                beatmapset_reason
                or duplicate_reason
                or first_public_failure
                or (_HIDDEN_RULE_REASON if hidden_blocked else None)
            )
            eligible = reason is None

            queue_results.append(
                {
                    "queue_id": queue_id,
                    "eligible": eligible,
                    "reason": reason,
                    "rules": public_rules,
                }
            )
    finally:
        if osu_client_cm is not None:
            await osu_client_cm.__aexit__(None, None, None)

    return {
        "beatmapset_eligible": beatmapset_eligible,
        "beatmapset_reason": beatmapset_reason,
        "queues": queue_results,
    }
