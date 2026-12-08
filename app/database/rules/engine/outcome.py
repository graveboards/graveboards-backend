"""Shared per-rule outcome classification for rule evaluation."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from connexion.exceptions import Forbidden

from app.database.rules.engine.evaluator import build_rule_node
from app.database.rules.exceptions import RuleViolationError

if TYPE_CHECKING:
    from app.database.models import QueueRule
    from app.database.rules.context import ExecutionContext

logger = logging.getLogger(__name__)

__all__ = ["RuleEvaluation", "RuleOutcome", "evaluate_rule"]


class RuleOutcome(Enum):
    """How one rule evaluation ended."""

    PASS = "pass"
    VIOLATION = "violation"
    RETRYABLE = "retryable"


@dataclass(frozen=True, slots=True)
class RuleEvaluation:
    """The classified result of evaluating one rule."""

    outcome: RuleOutcome
    detail: str | None = None


async def evaluate_rule(
    rule: QueueRule,
    context: ExecutionContext,
    *,
    timeout: float | None = None,
    build_error_outcome: RuleOutcome = RuleOutcome.VIOLATION,
) -> RuleEvaluation:
    """Evaluate one rule and classify the result without raising policy errors.

    A rule that cannot be built is reported as ``build_error_outcome`` so callers can
    decide whether a broken stored config is a policy violation or a retryable
    condition.
    """
    context.last_violation = None
    try:
        rule_node = build_rule_node({"type": rule.type, "config": rule.config or {}})
    except RuleViolationError as exc:
        logger.warning(
            "Invalid config for rule '%s' (id=%s): %s",
            rule.type,
            getattr(rule, "id", "?"),
            exc,
        )
        return RuleEvaluation(build_error_outcome, exc.detail)

    try:
        if timeout is None:
            passed = await rule_node.evaluate(context)
        else:
            async with asyncio.timeout(timeout):
                passed = await rule_node.evaluate(context)
    except TimeoutError:
        logger.warning("Rule '%s' timed out after %ss", rule.type, timeout)
        return RuleEvaluation(RuleOutcome.RETRYABLE)
    except RuleViolationError as exc:
        return RuleEvaluation(RuleOutcome.VIOLATION, exc.detail)
    except Forbidden as exc:
        return RuleEvaluation(
            RuleOutcome.VIOLATION,
            str(exc.detail) if exc.detail else None,
        )
    except Exception:
        logger.warning("Rule '%s' failed with an unexpected error", rule.type, exc_info=True)
        return RuleEvaluation(RuleOutcome.RETRYABLE)

    if passed:
        return RuleEvaluation(RuleOutcome.PASS)
    if isinstance(context.last_violation, RuleViolationError):
        return RuleEvaluation(RuleOutcome.VIOLATION, context.last_violation.detail)
    logger.warning(
        "Rule '%s' returned no pass and no violation; treating as retryable",
        rule.type,
    )
    return RuleEvaluation(RuleOutcome.RETRYABLE)
