"""Full-set grouping, membership paging and resource-specific SQL regression tests."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import insert, select, update

from api.grouping import grouped_response
from app.database.crud.r import _R
from app.database.grouping import grouping_expression
from app.database.models import (
    Beatmap,
    Beatmapset,
    BeatmapsetListing,
    BeatmapsetSnapshot,
    BeatmapSnapshot,
    ModelClass,
    Profile,
    Queue,
    Request,
    User,
)
from app.database.schemas import BeatmapsetSchema, QueueSchema, RequestSchema
from app.test_app import create_test_app
from tests._helpers.data import full_beatmapset_dict
from tests._helpers.mocks import MockSession

NOW = datetime(2026, 9, 19, 12, tzinfo=UTC)


@pytest.mark.asyncio
async def test_engine_search_can_page_members_without_duplicate_search_ctes(grouping_db, resources):
    params = {
        "group_by": "status",
        "_search": "Test Song",
        "_search_mode": "engine",
        "_filters": {"queue_id": {"eq": 1}},
        "_limit": 1,
    }
    metadata, _, _ = await grouped_response(grouping_db, Request, RequestSchema, dict(params))
    rows, _, headers = await grouped_response(
        grouping_db, Request, RequestSchema, {**params, "group_key": json.dumps("0")}
    )
    assert metadata["total_items"] == 4
    assert [row["id"] for row in rows] == [10]
    assert headers["X-Total-Count"] == "3"


@pytest.mark.asyncio
async def test_missing_values_are_distinct_from_real_unknown_labels(
    db_session, grouping_db, resources
):
    from sqlalchemy import update

    await db_session.execute(
        update(BeatmapsetSnapshot).where(BeatmapsetSnapshot.id == 101).values(source="No source")
    )
    body, _, _ = await grouped_response(
        grouping_db,
        Beatmapset,
        BeatmapsetSchema,
        {"group_by": "source"},
        where=Beatmapset.id.between(10, 14),
    )
    assert [(g["key"], g["label"], g["count"]) for g in body["groups"]] == [
        ("No source", "No source", 1),
        (None, "No source", 4),
    ]
    rows, _, headers = await grouped_response(
        grouping_db,
        Beatmapset,
        BeatmapsetSchema,
        {"group_by": "source", "group_key": "null"},
        where=Beatmapset.id.between(10, 14),
    )
    assert [row["id"] for row in rows] == [11, 12, 13, 14]
    assert headers["X-Total-Count"] == "4"


@pytest.mark.asyncio
async def test_search_and_nested_filters_are_applied_before_counting(grouping_db, resources):
    body, _, _ = await grouped_response(
        grouping_db,
        Request,
        RequestSchema,
        {
            "group_by": "status",
            "_filters": {"beatmapset_snapshot": {"artist": {"eq": "absent"}}},
        },
    )
    assert body["total_items"] == 0
    body, _, _ = await grouped_response(
        grouping_db, Queue, QueueSchema, {"group_by": "open", "_search": "Visible"}
    )
    assert body["total_items"] == 1
    assert body["groups"][0]["key"] == "true"


@pytest.mark.asyncio
async def test_map_bands_and_mixed_modes_keep_each_resource_once(db_session, resources):
    from app.database.models.associations import (
        beatmap_snapshot_beatmapset_snapshot_association as association,
    )

    for index, (stars, seconds, mode) in enumerate(
        [(0.99, 119, "osu"), (1, 120, "mania"), (6, 360, "mania")], start=1
    ):
        await db_session.execute(insert(Beatmap).values(id=index, beatmapset_id=10))
        await db_session.execute(
            insert(BeatmapSnapshot).values(
                id=index,
                beatmap_id=index,
                user_id=1,
                snapshot_number=1,
                beatmapset_id=10,
                accuracy=8,
                ar=9,
                bpm=180,
                checksum=f"map-{index}".ljust(32, "0"),
                count_circles=10,
                count_sliders=10,
                count_spinners=0,
                cs=4,
                difficulty_rating=stars,
                drain=5,
                failtimes={},
                hit_length=seconds,
                is_scoreable=True,
                last_updated=NOW,
                max_combo=30,
                mode=mode,
                mode_int=3 if mode == "mania" else 0,
                passcount=1,
                playcount=1,
                ranked=0,
                status="pending",
                total_length=seconds,
                url="https://osu.ppy.sh",
                version="Test",
            )
        )
        await db_session.execute(
            insert(association).values(beatmap_snapshot_id=index, beatmapset_snapshot_id=101)
        )

    async def keys(model, grouping):
        expression = grouping_expression(model, grouping, NOW, "UTC")
        # Other integration tests commit rows to the shared database, so read only ours.
        ids = range(10, 15) if model is Beatmapset else range(1, 4)
        return list(
            await db_session.scalars(
                select(expression.key.label("key"))
                .select_from(model)
                .where(model.id.in_(ids))
                .order_by(model.id)
            )
        )

    assert await keys(Beatmap, "stars") == ["0", "1", "6"]
    assert await keys(BeatmapSnapshot, "length") == ["0-120", "120-240", "360+"]
    assert await keys(Beatmap, "keys") == ["not_mania", "4", "4"]
    assert await keys(Beatmap, "artist") == ["New artist"] * 3
    assert await keys(Beatmapset, "modes") == ["multiple", None, None, None, None]


@pytest.fixture
def grouping_db(db_session):
    async def get_many(model, **kwargs):
        return await _R._get_instances(ModelClass.from_model(model), db_session, **kwargs)

    return SimpleNamespace(session=MockSession(db_session), get_many=get_many)


async def add_snapshot(session, set_id, snapshot_id, **overrides):
    raw = full_beatmapset_dict(
        id=snapshot_id,
        beatmapset_id=set_id,
        user_id=1,
        snapshot_number=snapshot_id,
        checksum=str(snapshot_id).zfill(32),
        last_updated=NOW,
        submitted_date=NOW,
        **overrides,
    )
    values = {
        key: value for key, value in raw.items() if key in BeatmapsetSnapshot.__table__.columns
    }
    await session.execute(insert(BeatmapsetSnapshot.__table__).values(**values))


@pytest.fixture
async def resources(db_session):
    await db_session.execute(insert(User).values([{"id": 1}, {"id": 2}]))
    await db_session.execute(
        insert(Profile).values(
            user_id=1, username="Current host", country_code="PL", playmode="osu"
        )
    )
    await db_session.execute(
        insert(Queue).values(
            [
                {
                    "id": 1,
                    "user_id": 1,
                    "name": "Visible",
                    "description": "",
                    "visibility": 0,
                    "is_open": True,
                },
                {
                    "id": 2,
                    "user_id": 2,
                    "name": "Hidden",
                    "description": "",
                    "visibility": 2,
                    "is_open": False,
                },
            ]
        )
    )
    for set_id in range(10, 15):
        await db_session.execute(insert(Beatmapset).values(id=set_id, user_id=1))
        await add_snapshot(db_session, set_id, set_id * 10, artist="Old artist", status="pending")
        await add_snapshot(
            db_session, set_id, set_id * 10 + 1, artist="New artist", status="ranked"
        )
        await db_session.execute(
            insert(Request).values(
                id=set_id,
                user_id=1,
                beatmapset_id=set_id,
                beatmapset_snapshot_id=set_id * 10,
                queue_id=1 if set_id < 14 else 2,
                comment="",
                status=0 if set_id < 13 else 1,
                created_at=NOW,
            )
        )


@pytest.mark.asyncio
async def test_counts_cover_all_matches_and_members_are_paged_and_sorted(grouping_db, resources):
    scope = {"_filters": {"queue_id": {"eq": 1}}, "_limit": 1, "_offset": 0}
    body, status, _ = await grouped_response(
        grouping_db, Request, RequestSchema, {**scope, "group_by": "status"}
    )
    assert status == 200
    assert body["total_items"] == 4
    assert body["total_groups"] == 2
    assert body["groups"] == [{"key": "0", "label": "Pending", "rank": 0, "count": 3}]
    next_groups, _, _ = await grouped_response(
        grouping_db, Request, RequestSchema, {**scope, "group_by": "status", "_offset": 1}
    )
    assert next_groups["groups"][0]["count"] == 1
    ids = []
    for offset in range(3):
        rows, _, headers = await grouped_response(
            grouping_db,
            Request,
            RequestSchema,
            {
                **scope,
                "group_by": "status",
                "group_key": json.dumps("0"),
                "_offset": offset,
                "_sorting": [{"field": "Request.id", "order": "desc"}],
            },
        )
        assert headers["X-Total-Count"] == "3"
        ids.extend(row["id"] for row in rows)
    assert ids == [12, 11, 10]


@pytest.mark.asyncio
async def test_membership_cannot_escape_the_existing_visibility_scope(grouping_db, resources):
    body, _, _ = await grouped_response(
        grouping_db, Queue, QueueSchema, {"group_by": "visibility"}, where=Queue.visibility == 0
    )
    assert body["total_items"] == 1
    assert [group["key"] for group in body["groups"]] == ["0"]
    rows, _, headers = await grouped_response(
        grouping_db,
        Queue,
        QueueSchema,
        {"group_by": "visibility", "group_key": json.dumps("2")},
        where=Queue.visibility == 0,
    )
    assert rows == []
    assert headers["X-Total-Count"] == "0"


@pytest.mark.asyncio
async def test_current_resources_use_latest_snapshot_but_requests_keep_submitted_snapshot(
    grouping_db, resources
):
    body, _, _ = await grouped_response(
        grouping_db,
        Beatmapset,
        BeatmapsetSchema,
        {"group_by": "artist"},
        where=Beatmapset.id.between(10, 14),
    )
    assert [(g["key"], g["count"]) for g in body["groups"]] == [("New artist", 5)]
    body, _, _ = await grouped_response(
        grouping_db,
        Request,
        RequestSchema,
        {"group_by": "artist"},
        where=Request.id.between(10, 14),
    )
    assert [(g["key"], g["count"]) for g in body["groups"]] == [("Old artist", 5)]
    body, _, _ = await grouped_response(
        grouping_db,
        Beatmapset,
        BeatmapsetSchema,
        {"group_by": "mapper"},
        where=Beatmapset.id.between(10, 14),
    )
    assert body["groups"][0]["key"] == "user:1"
    assert body["groups"][0]["label"] == "Current host"


@pytest.mark.asyncio
async def test_age_uses_calendar_days_in_the_requested_timezone(db_session, grouping_db, resources):
    from sqlalchemy import update

    await db_session.execute(
        update(Request)
        .where(Request.id == 10)
        .values(created_at=datetime(2026, 9, 18, 23, 30, tzinfo=UTC))
    )
    kwargs = {"group_by": "age", "group_reference": NOW.isoformat(), "_filters": {"id": {"eq": 10}}}
    utc, _, _ = await grouped_response(
        grouping_db, Request, RequestSchema, {**kwargs, "group_timezone": "UTC"}
    )
    warsaw, _, _ = await grouped_response(
        grouping_db, Request, RequestSchema, {**kwargs, "group_timezone": "Europe/Warsaw"}
    )
    assert utc["groups"][0]["key"] == "yesterday"
    assert warsaw["groups"][0]["key"] == "today"


GROUPINGS = [
    (Request, ["status", "age", "requester", "queue", "mapper", "artist", "beatmapset_status"]),
    (Beatmapset, ["status", "mapper", "artist", "updated", "modes", "source", "genre", "language"]),
    (
        BeatmapsetSnapshot,
        ["status", "mapper", "artist", "updated", "modes", "source", "genre", "language"],
    ),
    (Beatmap, ["mode", "stars", "beatmapset", "status", "length", "artist", "keys"]),
    (BeatmapSnapshot, ["mode", "stars", "beatmapset", "status", "length", "artist", "keys"]),
    (Queue, ["open", "owner", "visibility"]),
    (User, ["country", "mode"]),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "grouping"),
    [(model, grouping) for model, options in GROUPINGS for grouping in options],
)
async def test_every_grouping_executes_valid_postgresql(db_session, resources, model, grouping):
    expression = grouping_expression(model, grouping, NOW, "Europe/Warsaw")
    await db_session.execute(
        select(
            model.id,
            expression.key.label("key"),
            expression.label.label("label"),
            expression.rank.label("rank"),
        )
    )


@pytest.mark.asyncio
async def test_grouped_endpoints_through_connexion(db_session, resources):
    async def get_many(model, **kwargs):
        return await _R._get_instances(ModelClass.from_model(model), db_session, **kwargs)

    db = SimpleNamespace(session=MockSession(db_session), get_many=get_many)
    app = create_test_app(mock_db=db)

    async def app_with_state(scope, receive, send):
        scope.setdefault("state", {})
        await app(scope, receive, send)

    await db_session.execute(
        insert(BeatmapsetListing).values(beatmapset_id=10, beatmapset_snapshot_id=101)
    )
    await db_session.execute(insert(Beatmapset).values(id=987654321, user_id=1))
    await db_session.execute(
        update(BeatmapsetSnapshot)
        .where(BeatmapsetSnapshot.id == 101)
        .values(title="HTTP grouping fixture")
    )
    beatmapset_scope = {"filters[id][in]": "10,11,12,13,14"}

    async with AsyncClient(
        transport=ASGITransport(app=app_with_state), base_url="http://test"
    ) as client:
        plain = await client.get("/api/v1/beatmapsets", params=beatmapset_scope)
        assert plain.status_code == 200
        assert len(plain.json()) == 5

        headings = await client.get(
            "/api/v1/beatmapsets", params={**beatmapset_scope, "group_by": "status"}
        )
        assert headings.status_code == 200
        body = headings.json()
        assert body["total_items"] == 5
        assert body["total_groups"] == 1
        assert body["groups"] == [{"key": "ranked", "label": "Ranked", "rank": 4, "count": 5}]

        members = await client.get(
            "/api/v1/beatmapsets",
            params={**beatmapset_scope, "group_by": "status", "group_key": '"ranked"'},
        )
        assert members.status_code == 200
        assert len(members.json()) == 5
        assert members.headers["X-Total-Count"] == "5"

        null_members = await client.get(
            "/api/v1/beatmapsets",
            params={**beatmapset_scope, "group_by": "status", "group_key": "null"},
        )
        assert null_members.status_code == 200
        assert null_members.json() == []
        assert null_members.headers["X-Total-Count"] == "0"

        empty_key = await client.get(
            "/api/v1/beatmapsets",
            params={**beatmapset_scope, "group_by": "status", "group_key": ""},
        )
        assert empty_key.status_code == 400

        repeated_key = await client.get(
            "/api/v1/beatmapsets",
            params=[
                ("filters[id][in]", "10,11,12,13,14"),
                ("group_by", "status"),
                ("group_key", '"ranked"'),
                ("group_key", '"pending"'),
            ],
        )
        assert repeated_key.status_code == 400

        listing = await client.get(
            "/api/v1/beatmapsets/listings",
            params={"filters[title][eq]": "HTTP grouping fixture", "group_by": "status"},
        )
        assert listing.status_code == 200
        listing_body = listing.json()
        assert listing_body["total_items"] == 1
        assert listing_body["groups"] == [
            {"key": "ranked", "label": "Ranked", "rank": 4, "count": 1}
        ]
