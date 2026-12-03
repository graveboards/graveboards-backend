"""Edge-case coverage for schema-driven filter coercion."""

from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from app.exceptions import DeepObjectValidationError
from app.patches.uri_parsing import OpenAPIURIParserPatched
from app.patches.validators.filters import validate_filters
from app.spec import get_filter_schema


def _parse(schema_name: str, query: dict[str, list[str]]) -> tuple[dict[str, Any], dict[str, Any]]:
    schema = get_filter_schema(schema_name=schema_name)
    parser = OpenAPIURIParserPatched(
        [
            {
                "name": "filters",
                "in": "query",
                "style": "deepObject",
                "explode": True,
                "schema": schema,
            }
        ],
        {},
    )
    return parser.resolve_query(query)["filters"], schema


@pytest.mark.parametrize("value", ["2026-09-18", "2026-09-18T00:00:00"])
def test_date_only_and_naive_timestamps_are_rejected(value: str) -> None:
    filters, schema = _parse("RequestFilter", {"filters[created_at][gte]": [value]})

    with pytest.raises(DeepObjectValidationError):
        validate_filters(filters, schema)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-09-18T00:00:00Z", datetime(2026, 9, 18, tzinfo=UTC)),
        (
            "2026-09-18T05:30:00+05:30",
            datetime(2026, 9, 18, 5, 30, tzinfo=timezone(timedelta(hours=5, minutes=30))),
        ),
    ],
)
def test_timezone_aware_timestamps_are_parsed(value: str, expected: datetime) -> None:
    filters, schema = _parse("RequestFilter", {"filters[created_at][gte]": [value]})

    validate_filters(filters, schema)

    assert filters["created_at"]["gte"] == expected


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "Infinity"])
def test_non_finite_floats_are_rejected(value: str) -> None:
    filters, schema = _parse("BeatmapsetSnapshotFilter", {"filters[bpm][eq]": [value]})

    with pytest.raises(DeepObjectValidationError):
        validate_filters(filters, schema)


def test_nested_datetime_filter_parses_aware_value() -> None:
    filters, schema = _parse(
        "BeatmapsetFilter",
        {"filters[snapshots][last_updated][gte]": ["2026-09-18T00:00:00Z"]},
    )

    validate_filters(filters, schema)

    assert filters["snapshots"]["last_updated"]["gte"] == datetime(2026, 9, 18, tzinfo=UTC)


def test_nested_string_filter_keeps_numeric_text() -> None:
    filters, schema = _parse(
        "BeatmapSnapshotFilter",
        {"filters[beatmapset_snapshots][description][eq]": ["123"]},
    )

    validate_filters(filters, schema)

    assert filters["beatmapset_snapshots"]["description"]["eq"] == "123"


def test_repeated_scalar_filter_is_rejected() -> None:
    filters, schema = _parse("RequestFilter", {"filters[comment][eq]": ["first", "second"]})

    with pytest.raises(DeepObjectValidationError):
        validate_filters(filters, schema)


@pytest.mark.parametrize("operator", ["in", "not_in"])
def test_array_filters_cast_each_item(operator: str) -> None:
    filters, schema = _parse("RequestFilter", {f"filters[status][{operator}]": ["0", "1"]})

    validate_filters(filters, schema)

    assert filters["status"][operator] == [0, 1]
