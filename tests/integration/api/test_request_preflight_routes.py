"""Integration tests for the ephemeral preview and request preflight routes."""

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from app.exceptions import BadGateway, NotFound, TooManyRequests

pytestmark = [pytest.mark.integration]


@pytest.fixture
def auth_headers(admin_user_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {admin_user_token}"}


@pytest.fixture
def mock_rc() -> AsyncMock:
    rc = AsyncMock()
    rc.eval = AsyncMock(return_value=(1, 60))
    return rc


@pytest.fixture
def mock_db() -> AsyncMock:
    return AsyncMock()


def _preview_payload() -> dict[str, Any]:
    return {
        "beatmapset_id": 39804,
        "snapshot_number": 0,
        "is_archived": False,
        "artist": "xi",
        "artist_unicode": "xi",
        "title": "FREEDOM DiVE",
        "title_unicode": "FREEDOM DiVE",
        "creator": "Nakagawa-Kanon",
        "user_id": 2166508,
        "user_profile": {
            "user_id": 2166508,
            "username": "Nakagawa-Kanon",
            "avatar_url": "https://a.ppy.sh/2166508",
        },
        "covers": {"cover": "https://assets.ppy.sh/beatmaps/39804/covers/cover.jpg"},
        "status": "ranked",
        "ranked": 1,
        "bpm": 222.22,
        "genre": {"id": 3, "name": "Video Game"},
        "language": {"id": 5, "name": "Instrumental"},
        "play_count": 1000000,
        "favourite_count": 10000,
        "source": "",
        "submitted_date": "2015-01-01T00:00:00+00:00",
        "last_updated": "2015-01-01T00:00:00+00:00",
        "ranked_date": "2015-01-01T00:00:00+00:00",
        "preview_url": "https://b.ppy.sh/preview/39804.mp3",
        "video": False,
        "storyboard": False,
        "tags": "",
        "track_id": None,
        "beatmap_snapshots": [],
    }


def _eligibility() -> dict[str, Any]:
    return {
        "beatmapset_eligible": True,
        "beatmapset_reason": None,
        "queues": [
            {
                "queue_id": 1,
                "eligible": True,
                "reason": None,
                "rules": [
                    {
                        "rule_id": 10,
                        "type": "beatmap_star_rating",
                        "status": "pass",
                        "message": None,
                    }
                ],
            }
        ],
    }


def test_preview_returns_200(
    test_client_with_mocks: Any,
    auth_headers: dict[str, str],
    mock_rc: AsyncMock,
    mock_db: AsyncMock,
) -> None:
    client = test_client_with_mocks(mock_rc=mock_rc, mock_db=mock_db)

    with patch(
        "api.v1.beatmapsets.preview.load_beatmapset_preview",
        AsyncMock(return_value=({}, _preview_payload())),
    ):
        response = client.get("/api/v1/beatmapsets/39804/preview", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["beatmapset_id"] == 39804
    assert response.json()["is_archived"] is False


def test_preview_unknown_returns_404(
    test_client_with_mocks: Any,
    auth_headers: dict[str, str],
    mock_rc: AsyncMock,
    mock_db: AsyncMock,
) -> None:
    client = test_client_with_mocks(mock_rc=mock_rc, mock_db=mock_db)

    with patch(
        "api.v1.beatmapsets.preview.load_beatmapset_preview",
        AsyncMock(side_effect=NotFound("Beatmapset '1' was not found on osu!")),
    ):
        response = client.get("/api/v1/beatmapsets/1/preview", headers=auth_headers)

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/problem+json")


def test_preview_rate_limited_returns_429(
    test_client_with_mocks: Any,
    auth_headers: dict[str, str],
    mock_rc: AsyncMock,
    mock_db: AsyncMock,
) -> None:
    client = test_client_with_mocks(mock_rc=mock_rc, mock_db=mock_db)

    with patch(
        "api.v1.beatmapsets.preview.load_beatmapset_preview",
        AsyncMock(
            side_effect=TooManyRequests(
                "Too many requests. Please wait a moment and try again.",
                headers={"Retry-After": "42"},
            )
        ),
    ):
        response = client.get("/api/v1/beatmapsets/39804/preview", headers=auth_headers)

    assert response.status_code == 429
    assert response.headers["retry-after"] == "42"


def test_preview_bad_gateway_returns_502(
    test_client_with_mocks: Any,
    auth_headers: dict[str, str],
    mock_rc: AsyncMock,
    mock_db: AsyncMock,
) -> None:
    client = test_client_with_mocks(mock_rc=mock_rc, mock_db=mock_db)

    with patch(
        "api.v1.beatmapsets.preview.load_beatmapset_preview",
        AsyncMock(side_effect=BadGateway("Could not reach osu! right now.")),
    ):
        response = client.get("/api/v1/beatmapsets/39804/preview", headers=auth_headers)

    assert response.status_code == 502
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["title"] == "Bad Gateway"


def test_preview_requires_authentication(
    test_client_with_mocks: Any,
    mock_rc: AsyncMock,
    mock_db: AsyncMock,
) -> None:
    client = test_client_with_mocks(mock_rc=mock_rc, mock_db=mock_db)

    response = client.get("/api/v1/beatmapsets/39804/preview")

    assert response.status_code == 401


def test_check_returns_200(
    test_client_with_mocks: Any,
    auth_headers: dict[str, str],
    mock_rc: AsyncMock,
    mock_db: AsyncMock,
) -> None:
    client = test_client_with_mocks(mock_rc=mock_rc, mock_db=mock_db)

    with (
        patch(
            "api.v1.requests.check.load_beatmapset_preview",
            AsyncMock(return_value=({}, _preview_payload())),
        ),
        patch(
            "api.v1.requests.check.check_request_eligibility",
            AsyncMock(return_value=_eligibility()),
        ),
    ):
        response = client.post(
            "/api/v1/requests/check",
            json={"beatmapset_id": 39804, "queue_ids": [1]},
            headers=auth_headers,
        )

    assert response.status_code == 200
    body = response.json()
    assert body["beatmapset"]["beatmapset_id"] == 39804
    assert body["beatmapset_eligible"] is True
    assert body["queues"][0]["eligible"] is True


def test_check_unknown_returns_404(
    test_client_with_mocks: Any,
    auth_headers: dict[str, str],
    mock_rc: AsyncMock,
    mock_db: AsyncMock,
) -> None:
    client = test_client_with_mocks(mock_rc=mock_rc, mock_db=mock_db)

    with patch(
        "api.v1.requests.check.load_beatmapset_preview",
        AsyncMock(side_effect=NotFound("Beatmapset '1' was not found on osu!")),
    ):
        response = client.post(
            "/api/v1/requests/check",
            json={"beatmapset_id": 1, "queue_ids": [1]},
            headers=auth_headers,
        )

    assert response.status_code == 404


def test_check_rate_limited_returns_429(
    test_client_with_mocks: Any,
    auth_headers: dict[str, str],
    mock_db: AsyncMock,
) -> None:
    rc = AsyncMock()
    rc.eval = AsyncMock(return_value=(61, 30))
    client = test_client_with_mocks(mock_rc=rc, mock_db=mock_db)

    response = client.post(
        "/api/v1/requests/check",
        json={"beatmapset_id": 39804, "queue_ids": [1]},
        headers=auth_headers,
    )

    assert response.status_code == 429
    assert response.headers["retry-after"] == "30"


def test_check_bad_gateway_returns_502(
    test_client_with_mocks: Any,
    auth_headers: dict[str, str],
    mock_rc: AsyncMock,
    mock_db: AsyncMock,
) -> None:
    client = test_client_with_mocks(mock_rc=mock_rc, mock_db=mock_db)

    with patch(
        "api.v1.requests.check.load_beatmapset_preview",
        AsyncMock(side_effect=BadGateway("Could not reach osu! right now.")),
    ):
        response = client.post(
            "/api/v1/requests/check",
            json={"beatmapset_id": 39804, "queue_ids": [1]},
            headers=auth_headers,
        )

    assert response.status_code == 502
    assert response.headers["content-type"].startswith("application/problem+json")


def test_check_requires_authentication(
    test_client_with_mocks: Any,
    mock_rc: AsyncMock,
    mock_db: AsyncMock,
) -> None:
    client = test_client_with_mocks(mock_rc=mock_rc, mock_db=mock_db)

    response = client.post(
        "/api/v1/requests/check",
        json={"beatmapset_id": 39804, "queue_ids": [1]},
    )

    assert response.status_code == 401


def test_check_rejects_empty_queue_list(
    test_client_with_mocks: Any,
    auth_headers: dict[str, str],
    mock_rc: AsyncMock,
    mock_db: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GRAVEBOARDS_USE_PRODUCTION_VALIDATOR", "1")
    client = test_client_with_mocks(mock_rc=mock_rc, mock_db=mock_db)

    response = client.post(
        "/api/v1/requests/check",
        json={"beatmapset_id": 39804, "queue_ids": []},
        headers=auth_headers,
    )

    assert response.status_code == 400


def test_check_rejects_more_than_three_queues(
    test_client_with_mocks: Any,
    auth_headers: dict[str, str],
    mock_rc: AsyncMock,
    mock_db: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GRAVEBOARDS_USE_PRODUCTION_VALIDATOR", "1")
    client = test_client_with_mocks(mock_rc=mock_rc, mock_db=mock_db)

    response = client.post(
        "/api/v1/requests/check",
        json={"beatmapset_id": 39804, "queue_ids": [1, 2, 3, 4]},
        headers=auth_headers,
    )

    assert response.status_code == 400
