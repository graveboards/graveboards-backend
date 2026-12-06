from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

pytestmark = [pytest.mark.integration]


@pytest.fixture
def auth_headers(admin_user_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {admin_user_token}"}


def _manager(request: dict[str, Any], *, cache_path: Path | None = None) -> MagicMock:
    manager = MagicMock()
    manager.request = AsyncMock(return_value=request)
    manager.get_status = AsyncMock(return_value=request)
    manager.cache_path = MagicMock(return_value=cache_path)
    return manager


def test_audio_pending_returns_202(
    test_client_with_mocks: Any, auth_headers: dict[str, str]
) -> None:
    manager = _manager({"state": "pending", "source": "beatconnect-download"})
    client = test_client_with_mocks(mock_audio=manager)

    response = client.get("/api/v1/beatmapsets/1/audio?beatmap_id=2", headers=auth_headers)

    assert response.status_code == 202
    assert response.json() == {
        "state": "pending",
        "source": "beatconnect-download",
        "retry_after": 2,
    }
    assert response.headers["retry-after"] == "2"


def test_audio_ready_returns_ogg(
    test_client_with_mocks: Any, tmp_path: Path, auth_headers: dict[str, str]
) -> None:
    audio = tmp_path / "1.ogg"
    audio.write_bytes(b"OggS\x00")
    manager = _manager({"state": "ready"}, cache_path=audio)
    client = test_client_with_mocks(mock_audio=manager)

    response = client.get("/api/v1/beatmapsets/1/audio?beatmap_id=2", headers=auth_headers)

    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/ogg"
    assert response.content == b"OggS\x00"


def test_audio_unavailable_returns_404(
    test_client_with_mocks: Any, auth_headers: dict[str, str]
) -> None:
    manager = _manager({"state": "unavailable", "reason": "beatconnect_not_cached"})
    client = test_client_with_mocks(mock_audio=manager)

    response = client.get("/api/v1/beatmapsets/1/audio?beatmap_id=2", headers=auth_headers)

    assert response.status_code == 404
    assert response.json() == {
        "state": "unavailable",
        "reason": "beatconnect_not_cached",
    }


def test_audio_requires_beatmap_id(
    test_client_with_mocks: Any, auth_headers: dict[str, str]
) -> None:
    manager = _manager({"state": "pending", "source": "unknown"})
    client = test_client_with_mocks(mock_audio=manager)

    response = client.get("/api/v1/beatmapsets/1/audio", headers=auth_headers)

    assert response.status_code == 400


def test_status_returns_ready_url(
    test_client_with_mocks: Any, auth_headers: dict[str, str]
) -> None:
    manager = _manager({"state": "ready", "url": "/api/v1/beatmapsets/1/audio"})
    client = test_client_with_mocks(mock_audio=manager)

    response = client.get("/api/v1/beatmapsets/1/audio/status", headers=auth_headers)

    assert response.status_code == 200
    assert response.json() == {
        "state": "ready",
        "url": "/api/v1/beatmapsets/1/audio",
    }
