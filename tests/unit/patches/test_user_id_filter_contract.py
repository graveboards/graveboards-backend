"""Profiles and beatmap snapshots can be filtered by user ID."""

import pytest

from app.patches.uri_parsing import OpenAPIURIParserPatched
from app.patches.validators.filters import validate_filters
from app.spec import get_filter_schema


@pytest.mark.parametrize("schema_name", ["ProfileFilter", "BeatmapSnapshotFilter"])
@pytest.mark.parametrize(
    ("operator", "values", "expected"),
    [("eq", ["2"], 2), ("in", ["2"], [2]), ("in", ["2", "3"], [2, 3])],
)
def test_user_id_parses_and_validates(schema_name, operator, values, expected):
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

    filters = parser.resolve_query({f"filters[user_id][{operator}]": values})["filters"]
    validate_filters(filters, schema)

    assert filters["user_id"][operator] == expected
