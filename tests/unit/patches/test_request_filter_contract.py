"""Regression coverage for request filters through URI parsing and validation."""

from datetime import datetime

import pytest

from app.exceptions import DeepObjectValidationError
from app.patches.uri_parsing import OpenAPIURIParserPatched
from app.patches.validators.filters import validate_filters
from app.spec import get_filter_schema


@pytest.fixture
def request_filters():
    schema = get_filter_schema(schema_name="RequestFilter")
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
    return parser, schema


@pytest.mark.parametrize("text", ["123", "true", "false", "2026-09-18", "2026-09-18T00:00:00Z"])
@pytest.mark.parametrize("operator", ["eq", "regex", "in"])
def test_comment_preserves_text(request_filters, text, operator):
    parser, schema = request_filters
    filters = parser.resolve_query({f"filters[comment][{operator}]": [text]})["filters"]
    validate_filters(filters, schema)
    assert filters["comment"][operator] == ([text] if operator == "in" else text)


@pytest.mark.parametrize("field", ["created_at", "updated_at"])
@pytest.mark.parametrize("operator", ["gte", "lte", "eq", "in"])
def test_dates_parse_and_validate(request_filters, field, operator):
    parser, schema = request_filters
    filters = parser.resolve_query({f"filters[{field}][{operator}]": ["2026-09-18T00:00:00.000Z"]})[
        "filters"
    ]
    validate_filters(filters, schema)
    value = datetime.fromisoformat("2026-09-18T00:00:00+00:00")
    assert filters[field][operator] == ([value] if operator == "in" else value)


@pytest.mark.parametrize("values", [["0"], ["-1", "0", "1"]])
def test_status_membership_keeps_integer_arrays(request_filters, values):
    parser, schema = request_filters
    filters = parser.resolve_query({"filters[status][in]": values})["filters"]
    validate_filters(filters, schema)
    assert filters["status"]["in"] == [int(value) for value in values]


@pytest.mark.parametrize(
    ("field", "value"),
    [("user_id", "1.5"), ("beatmapset_id", "text"), ("created_at", "not-a-date")],
)
def test_invalid_values_still_fail_validation(request_filters, field, value):
    parser, schema = request_filters
    filters = parser.resolve_query({f"filters[{field}][eq]": [value]})["filters"]
    with pytest.raises(DeepObjectValidationError):
        validate_filters(filters, schema)
