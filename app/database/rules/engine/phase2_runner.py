"""Asynchronous Phase-2 runner evaluating Tier-3 (osu! API backed) rules."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from app.database.rules.engine.outcome import RuleOutcome, evaluate_rule
from app.database.rules.exceptions import RetryableValidationError
from app.database.rules.registry import effective_rule_tier

if TYPE_CHECKING:
    from app.database.models import QueueRule
    from app.database.rules.context import ExecutionContext

logger = logging.getLogger(__name__)

TIER3_TIMEOUT = 30


class Phase2Runner:
    """Runs Tier-3 validators concurrently with a per-rule timeout."""

    async def run(
        self,
        rules: list[QueueRule],
        context: ExecutionContext,
    ) -> list[str]:
        """Run Tier-3 validators and return the rule types that rejected the request.

        Outcomes are explicit. A genuine policy VIOLATION rejects the request;
        a RETRYABLE infrastructure/unexpected error does NOT silently accept or
        reject - it raises RetryableValidationError so the caller can avoid
        marking the work completed and retry it instead. Rejections take
        precedence over retryable errors.
        """
        tasks = []

        for rule in rules:
            if not rule.is_active:
                continue

            if not self._check_version(rule):
                continue

            tier = self._get_tier(rule)
            if tier != 3:
                continue

            tasks.append(self._validate_one(rule, context))

        if not tasks:
            return []

        outcomes = await asyncio.gather(*tasks)

        rejected = [rt for rt, outcome in outcomes if outcome is RuleOutcome.VIOLATION]
        retryable = [rt for rt, outcome in outcomes if outcome is RuleOutcome.RETRYABLE]

        if rejected:
            return rejected

        if retryable:
            raise RetryableValidationError(
                retryable,
                f"Tier-3 validation did not reach a terminal outcome for: {retryable}",
            )

        return []

    async def _validate_one(
        self,
        rule: QueueRule,
        context: ExecutionContext,
    ) -> tuple[str, RuleOutcome]:
        evaluation = await evaluate_rule(rule, context, timeout=TIER3_TIMEOUT)
        return rule.type, evaluation.outcome

    def _get_tier(self, rule: QueueRule) -> int:
        return effective_rule_tier(rule.type, rule.config or {})

    def _check_version(self, rule: QueueRule) -> bool:
        from app.database.rules.registry import get_validator

        validator_cls = get_validator(rule.type)
        if validator_cls is None:
            return True
        supported = rule.version in validator_cls.supported_versions
        if not supported:
            logger.error(
                "Skipping active rule id=%s type=%s: unsupported version '%s' (supported: %s)",
                getattr(rule, "id", "?"),
                rule.type,
                rule.version,
                sorted(validator_cls.supported_versions),
            )
        return supported
