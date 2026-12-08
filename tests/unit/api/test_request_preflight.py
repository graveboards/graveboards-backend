"""Unit tests for ephemeral beatmapset previews and pre-submission eligibility checks."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from authlib.integrations.base_client.errors import OAuthError

from app.beatmaps.preview import (
    fetch_ephemeral_beatmapset,
    serialize_beatmapset_preview,
)
from app.database.models import Queue, QueueRule, Request
from app.database.rules.engine.outcome import RuleEvaluation, RuleOutcome
from app.database.rules.engine.preflight import check_request_eligibility
from app.exceptions import BadGateway, NotFound, RateLimitExceededError, TooManyRequests
from app.redis_client import BEATMAPSET_PREVIEW_RATE_LIMIT_MAX
from app.redis_client.models import Beatmapset as CachedBeatmapset
from tests._helpers.data import full_beatmapset_dict
from tests._helpers.mocks import MockSession, mock_redis_client


def _beatmap_entry(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": 99001,
        "beatmapset_id": 11111,
        "user_id": 67890,
        "version": "Insane",
        "mode": "osu",
        "mode_int": 0,
        "difficulty_rating": 6.1,
        "total_length": 140,
        "hit_length": 120,
        "bpm": 180.0,
        "ar": 9.3,
        "cs": 4.0,
        "accuracy": 8.5,
        "drain": 5.5,
        "count_circles": 200,
        "count_sliders": 100,
        "count_spinners": 1,
        "max_combo": 500,
        "passcount": 10,
        "playcount": 50,
        "ranked": 0,
        "status": "wip",
        "is_scoreable": False,
        "checksum": "abc123",
        "deleted_at": None,
        "last_updated": "2024-01-01T00:00:00Z",
        "failtimes": {"fail": None, "exit": None},
        "url": "https://osu.ppy.sh/beatmaps/99001",
    }
    base.update(overrides)
    return base


def _sample_osu_beatmapset(**overrides: Any) -> dict[str, Any]:
    bs = full_beatmapset_dict(
        beatmaps=[_beatmap_entry()],
        user={"id": 67890, "username": "MapperName", "avatar_url": "https://a.ppy.sh/67890"},
    )
    bs.update(overrides)
    return bs


def _make_rule(
    rule_id: int,
    rule_type: str,
    config: dict[str, Any],
    *,
    is_public: bool = True,
    is_active: bool = True,
) -> QueueRule:
    return SimpleNamespace(
        id=rule_id,
        queue_id=1,
        type=rule_type,
        config=config,
        is_public=is_public,
        is_active=is_active,
        version="1.0",
    )  # type: ignore[return-value]


def _make_queue(*, queue_id: int = 1, is_open: bool = True, name: str = "Main Queue") -> Queue:
    return SimpleNamespace(
        id=queue_id,
        name=name,
        is_open=is_open,
        visibility=0,
        user_id=10,
    )  # type: ignore[return-value]


def _make_osu_client_cm(get_beatmapset: AsyncMock) -> MagicMock:
    client = MagicMock()
    client.get_beatmapset = get_beatmapset
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=client)
    cm.__aexit__ = AsyncMock(return_value=None)
    return cm


class TestEphemeralBeatmapsetPreview:
    """Tests for fetch_ephemeral_beatmapset and GET /api/v1/beatmapsets/{id}/preview."""

    async def test_fetches_from_osu_without_writing_to_db(self) -> None:
        rc = mock_redis_client()
        rc.exists = AsyncMock(return_value=0)
        rc.hgetall = AsyncMock(return_value={})
        db = AsyncMock()
        db.get = AsyncMock(return_value=None)
        osu_data = _sample_osu_beatmapset()
        get_bs = AsyncMock(return_value=osu_data)

        with patch("app.beatmaps.preview.OsuAPIClient", return_value=_make_osu_client_cm(get_bs)):
            result = await fetch_ephemeral_beatmapset(11111, rc, caller_user_id=42, db=db)

        assert result["id"] == 11111
        get_bs.assert_awaited_once_with(11111)
        db.add.assert_not_called()
        db.update.assert_not_called()

        serialized = serialize_beatmapset_preview(result, is_archived=False)
        assert serialized["beatmapset_id"] == 11111
        assert serialized["is_archived"] is False
        assert serialized["user_profile"]["avatar_url"] == "https://a.ppy.sh/67890"
        assert len(serialized["beatmap_snapshots"]) == 1
        assert serialized["beatmap_snapshots"][0]["beatmap_id"] == 99001

    async def test_cached_hit_skips_rate_limit_and_osu_client(self) -> None:
        osu_data = _sample_osu_beatmapset()
        serialized = CachedBeatmapset.model_validate(osu_data).serialize()
        rc = mock_redis_client()
        rc.exists = AsyncMock(return_value=0)
        rc.hgetall = AsyncMock(return_value=serialized)

        with patch("app.beatmaps.preview.OsuAPIClient") as osu_cls:
            result = await fetch_ephemeral_beatmapset(11111, rc, caller_user_id=42)

        assert result["id"] == 11111
        rc.eval.assert_not_awaited()
        osu_cls.assert_not_called()

    async def test_rate_limit_blocks_excess_uncached_lookups(self) -> None:
        rc = mock_redis_client()
        rc.exists = AsyncMock(return_value=0)
        rc.hgetall = AsyncMock(return_value={})
        rc.eval = AsyncMock(return_value=(BEATMAPSET_PREVIEW_RATE_LIMIT_MAX + 1, 30))

        with pytest.raises(TooManyRequests):
            await fetch_ephemeral_beatmapset(11111, rc, caller_user_id=42)

    async def test_osu_404_negative_caches_and_raises_not_found(self) -> None:
        rc = mock_redis_client()
        rc.exists = AsyncMock(return_value=0)
        rc.hgetall = AsyncMock(return_value={})
        rc.set = AsyncMock(return_value=True)
        response = httpx.Response(
            404, request=httpx.Request("GET", "https://osu.ppy.sh/api/v2/beatmapsets/999")
        )
        get_bs = AsyncMock(
            side_effect=httpx.HTTPStatusError("404", request=response.request, response=response)
        )

        with (
            patch("app.beatmaps.preview.OsuAPIClient", return_value=_make_osu_client_cm(get_bs)),
            pytest.raises(NotFound),
        ):
            await fetch_ephemeral_beatmapset(999, rc, caller_user_id=42)

        rc.set.assert_awaited_once()

    async def test_oauth_timeout_raises_bad_gateway(self) -> None:
        rc = mock_redis_client()
        rc.exists = AsyncMock(return_value=0)
        rc.hgetall = AsyncMock(return_value={})
        get_bs = AsyncMock(side_effect=TimeoutError("token refresh timed out"))

        with (
            patch("app.beatmaps.preview.OsuAPIClient", return_value=_make_osu_client_cm(get_bs)),
            pytest.raises(BadGateway),
        ):
            await fetch_ephemeral_beatmapset(11111, rc, caller_user_id=42)

    async def test_oauth_rate_limit_raises_too_many_requests(self) -> None:
        rc = mock_redis_client()
        rc.exists = AsyncMock(return_value=0)
        rc.hgetall = AsyncMock(return_value={})
        get_bs = AsyncMock(side_effect=RateLimitExceededError("oauth 429"))

        with (
            patch("app.beatmaps.preview.OsuAPIClient", return_value=_make_osu_client_cm(get_bs)),
            pytest.raises(TooManyRequests),
        ):
            await fetch_ephemeral_beatmapset(11111, rc, caller_user_id=42)

    async def test_oauth_error_raises_bad_gateway(self) -> None:
        rc = mock_redis_client()
        rc.exists = AsyncMock(return_value=0)
        rc.hgetall = AsyncMock(return_value={})
        get_bs = AsyncMock(
            side_effect=OAuthError(error="invalid_client", description="client auth failed")
        )

        with (
            patch("app.beatmaps.preview.OsuAPIClient", return_value=_make_osu_client_cm(get_bs)),
            pytest.raises(BadGateway),
        ):
            await fetch_ephemeral_beatmapset(11111, rc, caller_user_id=42)

    async def test_negative_cache_hit_short_circuits_before_osu(self) -> None:
        rc = mock_redis_client()
        rc.exists = AsyncMock(return_value=1)

        with (
            patch("app.beatmaps.preview.OsuAPIClient") as osu_cls,
            pytest.raises(NotFound),
        ):
            await fetch_ephemeral_beatmapset(999, rc, caller_user_id=42)

        osu_cls.assert_not_called()

    async def test_osu_500_propagates_bad_gateway(self) -> None:
        from api.v1.beatmapsets.preview import search as preview_search

        rc = mock_redis_client()
        db = AsyncMock()
        mock_req = MagicMock()
        mock_req.state.rc = rc
        mock_req.state.db = db

        with (
            patch("api.v1.beatmapsets.preview.request", mock_req),
            patch(
                "api.v1.beatmapsets.preview.load_beatmapset_preview",
                AsyncMock(side_effect=BadGateway("osu down")),
            ),
            pytest.raises(BadGateway),
        ):
            await preview_search.__wrapped__(11111, _caller_user_id=42)  # type: ignore[attr-defined]


class TestRequestPreflightCheck:
    """Tests for read-only pre-submission rule evaluation."""

    def _mock_db(
        self,
        *,
        queue: Queue | None,
        existing_request: Request | None = None,
    ) -> AsyncMock:
        db = AsyncMock()

        async def _get(model: Any, **kwargs: Any) -> Any:
            if model is Queue:
                return queue
            if model is Request:
                return existing_request
            return None

        db.get = AsyncMock(side_effect=_get)
        db.session = MockSession()
        return db

    async def test_blocks_already_ranked_beatmapset(self) -> None:
        rc = mock_redis_client()
        rc.exists = AsyncMock(return_value=0)
        db = self._mock_db(queue=_make_queue())
        ranked_bs = _sample_osu_beatmapset(status="ranked", ranked=1)

        with (
            patch(
                "app.database.rules.engine.preflight.can_read_queue", AsyncMock(return_value=True)
            ),
            patch(
                "app.database.rules.engine.preflight.RuleCRUD.get_rules", AsyncMock(return_value=[])
            ),
        ):
            result = await check_request_eligibility(
                ranked_bs,
                [1],
                caller_user_id=42,
                db=db,
                rc=rc,
            )

        assert result["beatmapset_eligible"] is False
        assert "ranked" in (result["beatmapset_reason"] or "")
        assert result["queues"][0]["eligible"] is False

    async def test_evaluates_all_public_rules_and_keeps_rate_limit_read_only(self) -> None:
        rc = mock_redis_client()
        rc.exists = AsyncMock(return_value=0)
        rc.get = AsyncMock(return_value="0")
        db = self._mock_db(queue=_make_queue())
        rules = [
            _make_rule(10, "beatmap_star_rating", {"min": 5.8, "max": 6.8, "logic": "any"}),
            _make_rule(11, "beatmap_duration", {"max_seconds": 180, "logic": "max"}),
            _make_rule(12, "rate_limit", {"max_requests": 1, "period": "week", "scope": "user"}),
            _make_rule(13, "never_ranked", {"ruleset": "osu", "normalize_versions": True}),
        ]

        with (
            patch(
                "app.database.rules.engine.preflight.can_read_queue", AsyncMock(return_value=True)
            ),
            patch(
                "app.database.rules.engine.preflight.RuleCRUD.get_rules",
                AsyncMock(return_value=rules),
            ),
        ):
            result = await check_request_eligibility(
                _sample_osu_beatmapset(),
                [1],
                caller_user_id=42,
                db=db,
                rc=rc,
            )

        assert result["beatmapset_eligible"] is True
        q = result["queues"][0]
        assert q["eligible"] is True
        statuses = {item["rule_id"]: item["status"] for item in q["rules"]}
        assert statuses == {10: "pass", 11: "pass", 12: "pass", 13: "deferred"}
        rc.eval.assert_not_awaited()
        rc.set.assert_not_awaited()

    async def test_hides_private_rule_details_when_blacklisted(self) -> None:
        rc = mock_redis_client()
        rc.exists = AsyncMock(return_value=0)
        db = self._mock_db(queue=_make_queue())
        rules = [
            _make_rule(
                10, "beatmap_star_rating", {"min": 5.0, "max": 7.0, "logic": "any"}, is_public=True
            ),
            _make_rule(99, "blacklist", {"scope": "user", "target": [42]}, is_public=False),
        ]

        with (
            patch(
                "app.database.rules.engine.preflight.can_read_queue", AsyncMock(return_value=True)
            ),
            patch(
                "app.database.rules.engine.preflight.RuleCRUD.get_rules",
                AsyncMock(return_value=rules),
            ),
        ):
            result = await check_request_eligibility(
                _sample_osu_beatmapset(),
                [1],
                caller_user_id=42,
                db=db,
                rc=rc,
            )

        q = result["queues"][0]
        assert q["eligible"] is False
        assert [r["rule_id"] for r in q["rules"]] == [10]
        assert "blacklist" not in (q["reason"] or "").lower()

    async def test_reports_star_rating_failure_and_does_not_short_circuit(self) -> None:
        rc = mock_redis_client()
        rc.exists = AsyncMock(return_value=0)
        db = self._mock_db(queue=_make_queue())
        rules = [
            _make_rule(10, "beatmap_star_rating", {"min": 7.0, "max": 8.0, "logic": "any"}),
            _make_rule(11, "beatmap_duration", {"max_seconds": 180, "logic": "max"}),
        ]

        with (
            patch(
                "app.database.rules.engine.preflight.can_read_queue", AsyncMock(return_value=True)
            ),
            patch(
                "app.database.rules.engine.preflight.RuleCRUD.get_rules",
                AsyncMock(return_value=rules),
            ),
        ):
            result = await check_request_eligibility(
                _sample_osu_beatmapset(),
                [1],
                caller_user_id=42,
                db=db,
                rc=rc,
            )

        q = result["queues"][0]
        assert q["eligible"] is False
        statuses = {item["rule_id"]: item["status"] for item in q["rules"]}
        assert statuses == {10: "fail", 11: "pass"}

    async def test_blocks_duplicate_request_and_closed_queue(self) -> None:
        rc = mock_redis_client()
        rc.exists = AsyncMock(return_value=0)
        existing_req = SimpleNamespace(id=500, beatmapset_id=11111, queue_id=1)
        db = self._mock_db(queue=_make_queue(is_open=True), existing_request=existing_req)  # type: ignore[arg-type]

        with (
            patch(
                "app.database.rules.engine.preflight.can_read_queue", AsyncMock(return_value=True)
            ),
            patch(
                "app.database.rules.engine.preflight.RuleCRUD.get_rules", AsyncMock(return_value=[])
            ),
        ):
            result = await check_request_eligibility(
                _sample_osu_beatmapset(),
                [1],
                caller_user_id=42,
                db=db,
                rc=rc,
            )

        assert result["queues"][0]["eligible"] is False
        assert "already been requested" in (result["queues"][0]["reason"] or "")

        closed_db = self._mock_db(queue=_make_queue(is_open=False))
        with patch(
            "app.database.rules.engine.preflight.can_read_queue", AsyncMock(return_value=True)
        ):
            closed_result = await check_request_eligibility(
                _sample_osu_beatmapset(),
                [1],
                caller_user_id=42,
                db=closed_db,
                rc=rc,
            )

        assert closed_result["queues"][0]["eligible"] is False
        assert "closed" in (closed_result["queues"][0]["reason"] or "")

    async def test_defers_unique_artist_title(self) -> None:
        rc = mock_redis_client()
        rc.exists = AsyncMock(return_value=0)
        db = self._mock_db(queue=_make_queue())
        rules = [_make_rule(20, "unique_artist_title", {"normalize_versions": True})]

        with (
            patch(
                "app.database.rules.engine.preflight.can_read_queue", AsyncMock(return_value=True)
            ),
            patch(
                "app.database.rules.engine.preflight.RuleCRUD.get_rules",
                AsyncMock(return_value=rules),
            ),
        ):
            result = await check_request_eligibility(
                _sample_osu_beatmapset(),
                [1],
                caller_user_id=42,
                db=db,
                rc=rc,
            )

        q = result["queues"][0]
        assert q["eligible"] is True
        assert q["rules"] == [
            {
                "rule_id": 20,
                "type": "unique_artist_title",
                "status": "deferred",
                "message": "Checked after you submit",
            }
        ]

    async def test_defers_tier3_composite(self) -> None:
        rc = mock_redis_client()
        rc.exists = AsyncMock(return_value=0)
        db = self._mock_db(queue=_make_queue())
        rules = [
            _make_rule(
                21,
                "composite",
                {
                    "operator": "and",
                    "rules": [{"type": "never_ranked", "config": {"ruleset": "osu"}}],
                },
            )
        ]

        with (
            patch(
                "app.database.rules.engine.preflight.can_read_queue", AsyncMock(return_value=True)
            ),
            patch(
                "app.database.rules.engine.preflight.RuleCRUD.get_rules",
                AsyncMock(return_value=rules),
            ),
        ):
            result = await check_request_eligibility(
                _sample_osu_beatmapset(),
                [1],
                caller_user_id=42,
                db=db,
                rc=rc,
            )

        q = result["queues"][0]
        assert q["eligible"] is True
        assert q["rules"][0]["status"] == "deferred"

    async def test_defers_malformed_composite_instead_of_failing(self) -> None:
        rc = mock_redis_client()
        rc.exists = AsyncMock(return_value=0)
        db = self._mock_db(queue=_make_queue())
        rules = [
            _make_rule(
                22,
                "composite",
                {
                    "operator": "xor",
                    "rules": [{"type": "beatmap_duration", "config": {"max_seconds": 180}}],
                },
            )
        ]

        with (
            patch(
                "app.database.rules.engine.preflight.can_read_queue", AsyncMock(return_value=True)
            ),
            patch(
                "app.database.rules.engine.preflight.RuleCRUD.get_rules",
                AsyncMock(return_value=rules),
            ),
        ):
            result = await check_request_eligibility(
                _sample_osu_beatmapset(),
                [1],
                caller_user_id=42,
                db=db,
                rc=rc,
            )

        q = result["queues"][0]
        assert q["eligible"] is True
        assert q["rules"][0]["status"] == "deferred"
        assert q["rules"][0]["message"] == "Checked when you submit"

    async def test_defers_retryable_rule_error(self) -> None:
        rc = mock_redis_client()
        rc.exists = AsyncMock(return_value=0)
        db = self._mock_db(queue=_make_queue())
        rules = [_make_rule(23, "beatmap_duration", {"max_seconds": 180, "logic": "max"})]

        with (
            patch(
                "app.database.rules.engine.preflight.can_read_queue", AsyncMock(return_value=True)
            ),
            patch(
                "app.database.rules.engine.preflight.RuleCRUD.get_rules",
                AsyncMock(return_value=rules),
            ),
            patch(
                "app.database.rules.engine.preflight.evaluate_rule",
                AsyncMock(return_value=RuleEvaluation(RuleOutcome.RETRYABLE)),
            ),
        ):
            result = await check_request_eligibility(
                _sample_osu_beatmapset(),
                [1],
                caller_user_id=42,
                db=db,
                rc=rc,
            )

        q = result["queues"][0]
        assert q["eligible"] is True
        assert q["rules"][0]["status"] == "deferred"
        assert q["rules"][0]["message"] == "Checked when you submit"

    async def test_unreadable_queue_reports_not_found(self) -> None:
        rc = mock_redis_client()
        rc.exists = AsyncMock(return_value=0)
        db = self._mock_db(queue=_make_queue())

        with patch(
            "app.database.rules.engine.preflight.can_read_queue", AsyncMock(return_value=False)
        ):
            result = await check_request_eligibility(
                _sample_osu_beatmapset(),
                [1],
                caller_user_id=42,
                db=db,
                rc=rc,
            )

        assert result["queues"][0] == {
            "queue_id": 1,
            "eligible": False,
            "reason": "Queue 1 was not found.",
            "rules": [],
        }

    async def test_ranked_beatmapset_skips_rule_evaluation(self) -> None:
        rc = mock_redis_client()
        rc.exists = AsyncMock(return_value=0)
        db = self._mock_db(queue=_make_queue())
        ranked_bs = _sample_osu_beatmapset(status="ranked", ranked=1)
        get_rules = AsyncMock(return_value=[])

        with (
            patch(
                "app.database.rules.engine.preflight.can_read_queue", AsyncMock(return_value=True)
            ),
            patch("app.database.rules.engine.preflight.RuleCRUD.get_rules", get_rules),
        ):
            result = await check_request_eligibility(
                ranked_bs,
                [1],
                caller_user_id=42,
                db=db,
                rc=rc,
            )

        get_rules.assert_not_awaited()
        assert result["queues"][0]["rules"] == []

    async def test_duplicate_request_skips_rule_evaluation(self) -> None:
        rc = mock_redis_client()
        rc.exists = AsyncMock(return_value=0)
        existing_req = SimpleNamespace(id=500, beatmapset_id=11111, queue_id=1)
        db = self._mock_db(queue=_make_queue(), existing_request=existing_req)  # type: ignore[arg-type]
        get_rules = AsyncMock(return_value=[])

        with (
            patch(
                "app.database.rules.engine.preflight.can_read_queue", AsyncMock(return_value=True)
            ),
            patch("app.database.rules.engine.preflight.RuleCRUD.get_rules", get_rules),
        ):
            result = await check_request_eligibility(
                _sample_osu_beatmapset(),
                [1],
                caller_user_id=42,
                db=db,
                rc=rc,
            )

        get_rules.assert_not_awaited()
        assert result["queues"][0]["rules"] == []


class TestPreflightOpenAPISpec:
    """Verify the OpenAPI spec resolves both new endpoints cleanly."""

    def test_spec_contains_preview_and_check_paths(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.spec import load_spec

        monkeypatch.setenv("GRAVEBOARDS_CLEAR_SPEC_CACHE", "1")
        spec = load_spec()
        paths = spec["paths"]
        assert "/beatmapsets/{beatmapset_id}/preview" in paths
        assert "get" in paths["/beatmapsets/{beatmapset_id}/preview"]
        assert "/requests/check" in paths
        assert "post" in paths["/requests/check"]
