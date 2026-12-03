"""Grouped collection queries sharing the ordinary endpoint's scope and authorization."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.sql.elements import ColumnElement

from api.utils import build_pydantic_include
from app.database.crud.r import _R
from app.database.grouping import grouping_expression
from app.database.models import ModelClass
from app.exceptions import BadRequest
from app.spec import get_include_schema

if TYPE_CHECKING:
    from pydantic import BaseModel

    from api.http_types import APIResponse
    from app.database import PostgresqlDB


def parse_reference(value: str | None) -> datetime:
    """Parse the stable date-bucket anchor shared by group pages."""
    if not value:
        return datetime.now(UTC)
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if date.tzinfo is None:
            raise ValueError("Naive timestamp")
        return date
    except (ValueError, TypeError) as error:
        raise BadRequest("group_reference must be an ISO timestamp with a time zone") from error


async def grouped_response(
    db: PostgresqlDB,
    model: Any,
    schema: type[BaseModel],
    kwargs: dict[str, Any],
    *,
    join: Any = None,
    where: Any = None,
    transform: Any = None,
) -> APIResponse | None:
    """Return group metadata or one independently paginated group, without fetching all resources."""
    grouping = kwargs.pop("group_by", None)
    has_key = "group_key" in kwargs
    raw_key = kwargs.pop("group_key", None)
    time_zone = kwargs.pop("group_timezone", "UTC")
    reference = kwargs.pop("group_reference", None)
    if not grouping:
        if has_key:
            raise BadRequest("group_key requires group_by")
        return None
    try:
        ZoneInfo(time_zone)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise BadRequest("Unknown grouping time zone") from error
    now = parse_reference(reference)
    expression = grouping_expression(model, grouping, now, time_zone)
    model_class = ModelClass.from_model(model)
    query_kwargs = dict(kwargs)
    if join is not None:
        query_kwargs["_join"] = join
    if where is not None:
        query_kwargs["_where"] = where
    membership_kwargs = {
        key: value
        for key, value in query_kwargs.items()
        if key
        not in {"_include", "_sorting", "_limit", "_offset", "_reversed", "_search_relevance"}
    }
    # Restrict the aggregate before counting: search, filters and queue visibility.
    matching = (
        _R._construct_stmt(model_class, _select="id", **membership_kwargs)
        .order_by(None)
        .distinct()
        .cte("matching_resources")
    )
    values = (
        select(
            model.id.label("id"),
            expression.key.label("key"),
            expression.label.label("label"),
            expression.rank.label("rank"),
        )
        .where(model.id.in_(select(matching.c.id)))
        .cte("group_values")
    )
    headers = {"Content-Type": "application/json", "Cache-Control": "private, no-store"}
    if has_key:
        try:
            key = json.loads(raw_key)
            if key is not None and not isinstance(key, str):
                raise ValueError("Invalid group key")
        except (TypeError, ValueError) as error:
            raise BadRequest("group_key must be a JSON string or null") from error
        condition = values.c.key.is_(None) if key is None else values.c.key == key
        member_ids = select(values.c.id).where(condition)
        # Apply membership beside the existing scope. Embedding the aggregate query here
        # would build the search engine's named CTEs twice in the same SQL statement.
        scope_where = query_kwargs.get("_where")
        scope_clauses = (
            []
            if scope_where is None
            else [scope_where]
            if isinstance(scope_where, ColumnElement)
            else list(scope_where)
        )
        group_condition = expression.key.is_(None) if key is None else expression.key == key
        query_kwargs["_where"] = [*scope_clauses, group_condition]
        sorting = list(query_kwargs.get("_sorting") or [])
        id_field = f"{model.__name__}.id"
        if not any(item["field"] == id_field for item in sorting):
            sorting.append({"field": id_field, "order": "asc"})
        if query_kwargs.get("_sorting") is not None or not query_kwargs.get("_search_relevance"):
            query_kwargs["_sorting"] = sorting
        rows = await db.get_many(model, **query_kwargs)
        async with db.session() as session:
            total = await session.scalar(select(func.count()).select_from(member_ids.subquery()))
        include = (
            build_pydantic_include(
                obj=rows[0],
                include_schema=get_include_schema(model_class),
                request_include=kwargs.get("_include"),
            )
            if rows
            else None
        )
        data = [schema.model_validate(row).model_dump(include=include) for row in rows]
        if transform:
            data = [transform(item) for item in data]
        return data, 200, {**headers, "X-Total-Count": str(total or 0)}

    groups = (
        select(
            values.c.key,
            func.min(values.c.label).label("label"),
            func.min(values.c.rank).label("rank"),
            func.count().label("count"),
        )
        .group_by(values.c.key)
        .subquery("resource_groups")
    )
    limit = min(100, max(1, int(kwargs.get("_limit") or 25)))
    offset = max(0, int(kwargs.get("_offset") or 0))
    stmt = (
        select(groups)
        .order_by(
            groups.c.key.is_(None),
            groups.c.rank.asc().nulls_last(),
            func.lower(groups.c.label),
            groups.c.key,
        )
        .limit(limit)
        .offset(offset)
    )
    async with db.session() as session:
        records = (await session.execute(stmt)).mappings().all()
        total_groups = await session.scalar(select(func.count()).select_from(groups))
        total_items = await session.scalar(select(func.count()).select_from(values))
    return (
        {
            "groups": [dict(row) for row in records],
            "totalGroups": total_groups or 0,
            "totalItems": total_items or 0,
            "reference": now.isoformat(),
            "timeZone": time_zone,
        },
        200,
        headers,
    )
