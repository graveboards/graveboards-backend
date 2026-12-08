"""Validate rule bodies against the published OpenAPI schemas."""

from collections.abc import Callable
from typing import Any

import pytest
from jsonschema import Draft4Validator

from app.spec import load_spec

pytestmark = [pytest.mark.unit]

RULE_CONFIGS: dict[str, dict[str, Any]] = {
    "rate_limit": {"max_requests": 1, "period": "day", "scope": "user"},
    "cooldown": {"cooldown_seconds": 30, "scope": "user"},
    "blacklist": {"scope": "user", "target": [123]},
    "beatmap_duration": {"max_seconds": 180, "logic": "max"},
    "beatmap_star_rating": {"min": 4, "max": 7, "logic": "any"},
    "beatmap_ar_range": {"min": 4, "max": 7, "logic": "any"},
    "beatmap_od_range": {"min": 4, "max": 7, "logic": "any"},
    "beatmap_hp_range": {"min": 4, "max": 7, "logic": "any"},
    "beatmap_cs_range": {"min": 4, "max": 7, "logic": "any"},
    "beatmap_drain_range": {"min": 4, "max": 7, "logic": "any"},
    "beatmap_bpm": {"min_bpm": 120, "max_bpm": 180, "logic": "any"},
    "beatmap_genre": {"genre_ids": [3]},
    "beatmap_language": {"language_ids": [5]},
    "beatmap_mode": {"allowed_modes": ["osu"]},
    "beatmap_difficulty_count": {"min": 1, "max": 3},
    "beatmap_storyboard": {"allowed": False},
    "beatmap_video": {"allowed": False},
    "beatmap_tags": {"tag_ids": [1], "logic": "any"},
    "beatmap_length": {"min_hit_length": 60, "logic": "any"},
    "composite": {
        "operator": "and",
        "rules": [{"type": "beatmap_duration", "config": {"max_seconds": 180}}],
    },
    "never_ranked": {"normalize_versions": True},
    "unique_artist_title": {"normalize_versions": True},
}

_BODY_BUILDERS: dict[str, Callable[[str, dict[str, Any]], dict[str, Any]]] = {
    "RuleCreate": lambda rule_type, config: {"type": rule_type, "config": config},
    "RuleUpdate": lambda _rule_type, config: {"config": config},
    "QueueRule": lambda rule_type, config: {
        "queue_id": 1,
        "type": rule_type,
        "config": config,
    },
}


@pytest.fixture(scope="module")
def rule_schemas() -> dict[str, dict[str, Any]]:
    spec = load_spec()
    return {
        "RuleCreate": spec["components"]["schemas"]["RuleCreate"],
        "RuleUpdate": spec["components"]["schemas"]["RuleUpdate"],
        "QueueRule": spec["paths"]["/queues/{queue_id}/rules"]["post"]["responses"]["201"][
            "content"
        ]["application/json"]["schema"],
    }


@pytest.mark.parametrize("schema_name", sorted(_BODY_BUILDERS))
@pytest.mark.parametrize("rule_type", sorted(RULE_CONFIGS))
def test_rule_config_is_accepted(
    schema_name: str,
    rule_type: str,
    rule_schemas: dict[str, dict[str, Any]],
) -> None:
    body = _BODY_BUILDERS[schema_name](rule_type, RULE_CONFIGS[rule_type])

    errors = list(Draft4Validator(rule_schemas[schema_name]).iter_errors(body))

    assert not errors, f"{schema_name} rejected {rule_type}: {errors[0].message}"


def test_star_rating_range_is_not_ambiguous(
    rule_schemas: dict[str, dict[str, Any]],
) -> None:
    """A min/max/logic shape matches several config schemas and must still pass."""
    body = {
        "type": "beatmap_star_rating",
        "config": {"min": 4, "max": 7, "logic": "any"},
    }

    errors = list(Draft4Validator(rule_schemas["RuleCreate"]).iter_errors(body))

    assert not errors


def test_never_ranked_defaults_without_ruleset(
    rule_schemas: dict[str, dict[str, Any]],
) -> None:
    """The server defaults ruleset to osu, so the body may omit it."""
    body = {"type": "never_ranked", "config": {"normalize_versions": True}}

    errors = list(Draft4Validator(rule_schemas["RuleCreate"]).iter_errors(body))

    assert not errors


def test_unknown_config_field_is_rejected(
    rule_schemas: dict[str, dict[str, Any]],
) -> None:
    body = {
        "type": "rate_limit",
        "config": {"max_requests": 1, "period": "day", "scope": "user", "bogus": 1},
    }

    errors = list(Draft4Validator(rule_schemas["RuleCreate"]).iter_errors(body))

    assert errors
