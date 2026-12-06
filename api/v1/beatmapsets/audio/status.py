"""Report full-audio preparation status for a beatmapset."""

from __future__ import annotations

from typing import TYPE_CHECKING

from connexion import request

if TYPE_CHECKING:
    from api.http_types import APIResponse
    from app.audio import AudioManager

__all__ = ["search"]

PUBLIC_FIELDS = ("state", "source", "reason", "url")


async def search(beatmapset_id: int) -> APIResponse:
    """Return the current full-audio state for a beatmapset."""
    manager: AudioManager = request.state.audio
    status = await manager.get_status(beatmapset_id)
    body = {key: status[key] for key in PUBLIC_FIELDS if key in status}
    return body, 200, {"Content-Type": "application/json"}
