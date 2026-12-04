"""SQL expressions for one exclusive group per resource, independent of page size."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from typing import cast as type_cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import Date, Integer, String, case, cast, func, literal, select
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement

from app.database.models import (
    Beatmap,
    Beatmapset,
    BeatmapsetSnapshot,
    BeatmapSnapshot,
    Profile,
    Queue,
    Request,
    User,
)
from app.database.models.associations import (
    beatmap_snapshot_beatmapset_snapshot_association as association,
)
from app.exceptions import BadRequest

if TYPE_CHECKING:
    from datetime import datetime

# En dashes in display labels denote ranges, matching the frontend labels.
# ruff: noqa: RUF001
type Expr = ColumnElement[Any] | InstrumentedAttribute[Any]


@dataclass(frozen=True)
class GroupExpression:
    """Stable identity, display label and ordering for a SQL grouping."""

    key: Expr
    label: Expr
    rank: Expr
    unknown_label: str


def _scalar(model: Any, field: str, condition: Any) -> Expr:
    return (
        select(getattr(model, field))
        .where(condition)
        .correlate_except(model)
        .limit(1)
        .scalar_subquery()
    )


def _clean(value: Expr) -> Expr:
    return func.nullif(func.trim(cast(value, String)), "")


def _named(value: Expr, unknown: str, label: Expr | None = None) -> GroupExpression:
    key = _clean(value)
    return GroupExpression(
        key,
        func.coalesce(_clean(label) if label is not None else key, unknown),
        literal(0),
        unknown,
    )


def _choices(value: Expr, entries: list[tuple[str, str]], unknown: str) -> GroupExpression:
    text = cast(value, String)
    key = case((text.in_([entry[0] for entry in entries]), text), else_=None)
    label = case(dict(entries), value=text, else_=unknown)
    rank = case(
        {key: index for index, (key, _) in enumerate(entries)}, value=text, else_=2147483647
    )
    return GroupExpression(key, label, rank, unknown)


STATUSES = [
    (key, "WIP" if key == "wip" else key.capitalize())
    for key in ["graveyard", "wip", "pending", "qualified", "ranked", "approved", "loved"]
]
MODES = [("osu", "osu!"), ("taiko", "osu!taiko"), ("fruits", "osu!catch"), ("mania", "osu!mania")]


def _age(value: Expr, now: datetime, time_zone: str, unknown: str) -> GroupExpression:
    try:
        today = now.astimezone(ZoneInfo(time_zone)).date()
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise BadRequest("Unknown grouping time zone") from error
    days = literal(today, type_=Date) - cast(func.timezone(time_zone, value), Date)
    key = case(
        (value.is_(None), None),
        (days < 0, "future"),
        (days == 0, "today"),
        (days == 1, "yesterday"),
        (days < 7, "2-6"),
        (days < 30, "7-29"),
        else_="30+",
    )
    return _choices(
        key,
        [
            ("future", "Future dates"),
            ("today", "Today"),
            ("yesterday", "Yesterday"),
            ("2-6", "2–6 days ago"),
            ("7-29", "7–29 days ago"),
            ("30+", "30+ days ago"),
        ],
        unknown,
    )


def _user_group(
    user_id: Expr, fallback: Expr | None = None, unknown: str = "Unknown host"
) -> GroupExpression:
    username = _scalar(Profile, "username", Profile.user_id == user_id)
    label = func.coalesce(
        _clean(username),
        _clean(fallback) if fallback is not None else None,
        literal("User ") + cast(user_id, String),
        unknown,
    )
    return GroupExpression(literal("user:") + cast(user_id, String), label, literal(0), unknown)


def _snapshot_id(model: Any, snapshot_model: Any) -> Expr:
    if model is snapshot_model:
        return type_cast("Expr", model.id)
    if model is Request:
        return Request.beatmapset_snapshot_id
    foreign_key = "beatmapset_id" if snapshot_model is BeatmapsetSnapshot else "beatmap_id"
    return (
        select(snapshot_model.id)
        .where(getattr(snapshot_model, foreign_key) == model.id)
        .order_by(snapshot_model.snapshot_number.desc(), snapshot_model.id.desc())
        .correlate(model)
        .limit(1)
        .scalar_subquery()
    )


def grouping_expression(
    model: Any, grouping: str, now: datetime, time_zone: str
) -> GroupExpression:
    """Resolve only allowlisted groupings; never treat user input as SQL identifiers."""
    if model is Request:
        if grouping == "status":
            return _choices(
                Request.status,
                [
                    ("0", "Pending"),
                    ("5", "On Hold"),
                    ("1", "Accepted"),
                    ("2", "Modded"),
                    ("3", "Nominated"),
                    ("4", "Ranked"),
                    ("-1", "Rejected"),
                    ("-2", "Cancelled"),
                ],
                "Unknown status",
            )
        if grouping == "age":
            return _age(Request.created_at, now, time_zone, "Unknown request date")
        if grouping == "requester":
            return _user_group(Request.user_id, unknown="Unknown requester")
        if grouping == "queue":
            return _named(
                cast(Request.queue_id, String),
                "Unknown queue",
                func.coalesce(
                    _scalar(Queue, "name", Queue.id == Request.queue_id),
                    literal("Queue ") + cast(Request.queue_id, String),
                ),
            )
        if grouping not in {"artist", "mapper", "beatmapset_status"}:
            raise BadRequest("Unsupported request grouping")
        if grouping == "beatmapset_status":
            grouping = "status"

    if model in (Request, Beatmapset, BeatmapsetSnapshot):
        sid = _snapshot_id(model, BeatmapsetSnapshot)

        def field(name: str) -> Expr:
            return (
                getattr(BeatmapsetSnapshot, name)
                if model is BeatmapsetSnapshot
                else _scalar(BeatmapsetSnapshot, name, BeatmapsetSnapshot.id == sid)
            )

        if grouping == "artist":
            return _named(field("artist"), "Unknown artist")
        if grouping == "mapper":
            return _user_group(field("user_id"), field("creator"))
        if grouping == "status":
            return _choices(field("status"), STATUSES, "Unknown status")
        if grouping == "updated":
            return _age(field("last_updated"), now, time_zone, "Unknown update date")
        if grouping == "source":
            return _named(field("source"), "No source")
        if grouping in {"genre", "language"}:
            return _named(field(grouping)["name"].astext, f"Unknown {grouping}")
        if grouping == "modes":
            modes = (
                select(
                    case(
                        (func.count(func.distinct(BeatmapSnapshot.mode)) > 1, "multiple"),
                        else_=func.min(BeatmapSnapshot.mode),
                    )
                )
                .select_from(association)
                .join(BeatmapSnapshot, BeatmapSnapshot.id == association.c.beatmap_snapshot_id)
                .where(
                    association.c.beatmapset_snapshot_id == sid,
                    BeatmapSnapshot.mode.in_([key for key, _ in MODES]),
                )
                .correlate(model)
                .scalar_subquery()
            )
            return _choices(modes, [*MODES, ("multiple", "Multiple modes")], "Unknown mode")

    if model in (Beatmap, BeatmapSnapshot):
        sid = _snapshot_id(model, BeatmapSnapshot)

        def map_field(name: str) -> Expr:
            return (
                getattr(BeatmapSnapshot, name)
                if model is BeatmapSnapshot
                else _scalar(BeatmapSnapshot, name, BeatmapSnapshot.id == sid)
            )

        set_id = map_field("beatmapset_id")

        def set_field(name: str) -> Expr:
            return (
                select(getattr(BeatmapsetSnapshot, name))
                .select_from(association)
                .join(
                    BeatmapsetSnapshot,
                    BeatmapsetSnapshot.id == association.c.beatmapset_snapshot_id,
                )
                .where(association.c.beatmap_snapshot_id == sid)
                .order_by(BeatmapsetSnapshot.snapshot_number.desc(), BeatmapsetSnapshot.id.desc())
                .correlate(model)
                .limit(1)
                .scalar_subquery()
            )

        if grouping == "mode":
            return _choices(map_field("mode"), MODES, "Unknown mode")
        if grouping == "status":
            return _choices(map_field("status"), STATUSES, "Unknown status")
        if grouping == "stars":
            rating = map_field("difficulty_rating")
            number = case((rating >= 0, cast(func.floor(rating), Integer)), else_=None)
            return GroupExpression(
                cast(number, String),
                func.coalesce(
                    cast(number, String) + literal("–<") + cast(number + 1, String) + literal("★"),
                    "Unknown star rating",
                ),
                number,
                "Unknown star rating",
            )
        if grouping == "length":
            length = map_field("total_length")
            key = case(
                (length.is_(None) | (length < 0), None),
                (length < 120, "0-120"),
                (length < 240, "120-240"),
                (length < 360, "240-360"),
                else_="360+",
            )
            return _choices(
                key,
                [
                    ("0-120", "Under 2 minutes"),
                    ("120-240", "2–<4 minutes"),
                    ("240-360", "4–<6 minutes"),
                    ("360+", "6+ minutes"),
                ],
                "Unknown length",
            )
        if grouping == "beatmapset":
            return _named(
                cast(set_id, String),
                "Unknown beatmapset",
                func.coalesce(
                    set_field("artist") + literal(" – ") + set_field("title"),
                    literal("Beatmapset ") + cast(set_id, String),
                ),
            )
        if grouping == "artist":
            return _named(set_field("artist"), "Unknown artist")
        if grouping == "keys":
            mode, cs = map_field("mode"), cast(map_field("cs"), Integer)
            key = case(
                (mode.is_(None), None),
                (mode != "mania", "not_mania"),
                (cs > 0, cast(cs, String)),
                else_=None,
            )
            label = case(
                (key.is_(None), "Unknown key count"),
                (key == "not_mania", "Other game modes"),
                else_=func.coalesce(cast(cs, String) + literal("K"), "Unknown key count"),
            )
            return GroupExpression(
                key, label, case((key == "not_mania", 100), else_=cs), "Unknown key count"
            )

    if model is Queue:
        if grouping == "open":
            return _choices(Queue.is_open, [("true", "Open"), ("false", "Closed")], "Unknown state")
        if grouping == "owner":
            return _user_group(Queue.user_id, unknown="Unknown owner")
        if grouping == "visibility":
            return _choices(
                Queue.visibility,
                [("0", "Public"), ("1", "Unlisted"), ("2", "Private")],
                "Unknown visibility",
            )
    if model is User:
        if grouping == "country":
            return _named(
                _scalar(Profile, "country_code", Profile.user_id == User.id), "Unknown country"
            )
        if grouping == "mode":
            return _choices(
                _scalar(Profile, "playmode", Profile.user_id == User.id), MODES, "Unknown mode"
            )
    raise BadRequest("Unsupported grouping for this resource")
