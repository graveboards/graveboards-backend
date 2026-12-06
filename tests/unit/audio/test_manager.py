from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from app.audio import AudioManager
from app.audio.manager import STATUS_KEY


class _Lock:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *args: object) -> None:
        return None


class _FakeRedis:
    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def hset(self, key: str, mapping: dict[str, str] | None = None) -> int:
        self.hashes.setdefault(key, {}).update(mapping or {})
        return len(mapping or {})

    async def expire(self, key: str, ttl: int) -> bool:
        return True

    def lock_ctx(self, *args: object, **kwargs: object) -> _Lock:
        return _Lock()


def _manager(
    tmp_path: Path,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AudioManager:
    return AudioManager(
        _FakeRedis(),  # type: ignore[arg-type]
        cache_dir=tmp_path,
        base_url="https://beatconnect.test",
        transport=transport,
    )


def _transport(handler: object) -> httpx.MockTransport:
    return httpx.MockTransport(handler)  # type: ignore[arg-type]


@pytest.mark.unit
def test_is_cached_requires_non_empty_file(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    path = manager.cache_path(1)

    path.write_bytes(b"")
    assert manager.is_cached(1) is False

    path.write_bytes(b"OggS")
    assert manager.is_cached(1) is True


@pytest.mark.unit
async def test_get_status_ready_when_cached(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    manager.cache_path(1).write_bytes(b"OggS")

    assert await manager.get_status(1) == {
        "state": "ready",
        "url": "/api/v1/beatmapsets/1/audio",
    }


@pytest.mark.unit
async def test_get_status_idle_without_record(tmp_path: Path) -> None:
    manager = _manager(tmp_path)

    assert await manager.get_status(1) == {"state": "idle"}


@pytest.mark.unit
async def test_get_status_ignores_stale_ready(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    manager._rc.hashes[STATUS_KEY.format(beatmapset_id=1)] = {"state": "ready"}  # type: ignore[attr-defined]

    assert await manager.get_status(1) == {"state": "idle"}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"cached": True, "dmca_removed": False}, "beatconnect-cache"),
        ({"cached": False, "dmca_removed": False}, "beatconnect-download"),
        ({"cached": False, "dmca_removed": True}, "unavailable"),
    ],
)
async def test_beatconnect_source_maps_cache_state(
    tmp_path: Path,
    payload: dict[str, bool],
    expected: str,
) -> None:
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    manager = _manager(tmp_path, _transport(handler))

    assert await manager._beatconnect_source(1) == expected


@pytest.mark.unit
async def test_beatconnect_source_treats_missing_endpoint_as_unknown(
    tmp_path: Path,
) -> None:
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="<html>not found</html>")

    manager = _manager(tmp_path, _transport(handler))

    assert await manager._beatconnect_source(1) == "unknown"


@pytest.mark.unit
async def test_beatconnect_source_treats_json_404_as_unavailable(
    tmp_path: Path,
) -> None:
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"success": False, "error": "Beatmapset not found"})

    manager = _manager(tmp_path, _transport(handler))

    assert await manager._beatconnect_source(1) == "unavailable"


@pytest.mark.unit
async def test_download_uses_cached_only_for_cached_source(tmp_path: Path) -> None:
    seen: dict[str, str | None] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        seen["cached_only"] = request.url.params.get("cached_only")
        return httpx.Response(200, content=b"ID3")

    manager = _manager(tmp_path, _transport(handler))
    destination = tmp_path / "source"

    await manager._download(1, 2, "beatconnect-cache", destination)

    assert seen["cached_only"] == "1"
    assert destination.read_bytes() == b"ID3"


@pytest.mark.unit
async def test_download_omits_cached_only_for_download_source(tmp_path: Path) -> None:
    seen: dict[str, str | None] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        seen["cached_only"] = request.url.params.get("cached_only")
        return httpx.Response(200, content=b"ID3")

    manager = _manager(tmp_path, _transport(handler))

    await manager._download(1, 2, "beatconnect-download", tmp_path / "source")

    assert seen["cached_only"] is None


@pytest.mark.unit
async def test_transcode_uses_opus(tmp_path: Path, mocker: object) -> None:
    manager = _manager(tmp_path)
    process = AsyncMock()
    process.communicate = AsyncMock(return_value=(b"", b""))
    process.returncode = 0
    exec_mock = mocker.patch(  # type: ignore[attr-defined]
        "app.audio.manager.asyncio.create_subprocess_exec",
        AsyncMock(return_value=process),
    )

    await manager._transcode(tmp_path / "in.mp3", tmp_path / "out.ogg")

    command = exec_mock.await_args.args
    assert "libopus" in command
    assert "64k" in command
    assert "ogg" in command


@pytest.mark.unit
async def test_request_starts_pending_job(tmp_path: Path, mocker: object) -> None:
    manager = _manager(tmp_path)
    mocker.patch.object(  # type: ignore[attr-defined]
        manager, "_beatconnect_source", AsyncMock(return_value="beatconnect-cache")
    )
    mocker.patch.object(manager, "_build", AsyncMock())  # type: ignore[attr-defined]

    status = await manager.request(1, 2)

    assert status["state"] == "pending"
    assert status["source"] == "beatconnect-cache"
    assert len(manager._tasks) == 1
    await manager.shutdown()
