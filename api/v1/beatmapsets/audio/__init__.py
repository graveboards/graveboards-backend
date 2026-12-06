"""Serve cached full audio for a beatmapset."""

from __future__ import annotations

from typing import TYPE_CHECKING

from connexion import request
from starlette.responses import FileResponse

from app.audio.settings import FULL_AUDIO_ENABLED

if TYPE_CHECKING:
    from api.http_types import APIResponse
    from app.audio import AudioManager

__all__ = ["search"]


async def search(beatmapset_id: int, beatmap_id: int) -> APIResponse:
    """Return the cached Opus audio, or 202 while it is being prepared."""
    if not FULL_AUDIO_ENABLED:
        return (
            {"state": "unavailable", "reason": "disabled"},
            404,
            {"Content-Type": "application/json"},
        )

    manager: AudioManager = request.state.audio
    status = await manager.request(beatmapset_id, beatmap_id)

    if status["state"] == "ready":
        return FileResponse(  # type: ignore[return-value]
            manager.cache_path(beatmapset_id),
            media_type="audio/ogg",
            headers={
                "Content-Disposition": f'inline; filename="{beatmapset_id}.ogg"',
                "Cache-Control": "private, max-age=604800",
            },
        )

    if status["state"] == "pending":
        return (
            {
                "state": "pending",
                "source": status.get("source"),
                "retry_after": 2,
            },
            202,
            {"Retry-After": "2", "Content-Type": "application/json"},
        )

    return (
        {"state": "unavailable", "reason": status.get("reason")},
        404,
        {"Content-Type": "application/json"},
    )
