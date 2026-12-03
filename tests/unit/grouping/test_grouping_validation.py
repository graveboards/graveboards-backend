"""Grouping contract validation without database access."""

from unittest.mock import MagicMock

import pytest

from api.grouping import grouped_response
from app.database.models import Request
from app.database.schemas import RequestSchema
from app.exceptions import BadRequest


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params",
    [
        {"group_by": "not-a-group"},
        {"group_by": "status", "group_key": "123"},
        {"group_by": "status", "group_key": "{}"},
        {"group_by": "status", "group_key": "oops"},
        {"group_key": '"0"'},
        {"group_by": "status", "group_timezone": "not-a-zone"},
        {"group_by": "age", "group_reference": "2026-09-19"},
    ],
)
async def test_invalid_grouping_parameters_fail_before_querying(params):
    db = MagicMock()
    with pytest.raises(BadRequest):
        await grouped_response(db, Request, RequestSchema, params)
    db.session.assert_not_called()
    db.get_many.assert_not_called()


@pytest.mark.asyncio
async def test_ordinary_queries_are_unchanged():
    params = {"_limit": 10, "_filters": {"status": {"eq": 0}}, "group_timezone": "UTC"}
    assert await grouped_response(MagicMock(), Request, RequestSchema, params) is None
    assert params == {"_limit": 10, "_filters": {"status": {"eq": 0}}}
