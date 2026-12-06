"""Full-audio configuration."""

from __future__ import annotations

import os
from pathlib import Path

INSTANCE_DIR = Path("instance").resolve()


def _bool_env(name: str, default: bool) -> bool:
    return os.getenv(name, "true" if default else "false").lower() in (
        "true",
        "1",
        "yes",
    )


def _float_env(name: str, default: float) -> float:
    return float(os.getenv(name, str(default)))


def _int_env(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


AUDIO_CACHE_DIR = Path(os.getenv("AUDIO_CACHE_DIR", str(INSTANCE_DIR / "audio")))
BEATCONNECT_AUDIO_BASE_URL = os.getenv(
    "BEATCONNECT_AUDIO_BASE_URL", "https://beatconnect.io"
).rstrip("/")
FULL_AUDIO_ENABLED = _bool_env("FULL_AUDIO_ENABLED", True)
AUDIO_OPUS_BITRATE = os.getenv("AUDIO_OPUS_BITRATE", "64k")
AUDIO_FETCH_TIMEOUT_SECONDS = _float_env("AUDIO_FETCH_TIMEOUT_SECONDS", 300.0)
AUDIO_TRANSCODE_TIMEOUT_SECONDS = _float_env("AUDIO_TRANSCODE_TIMEOUT_SECONDS", 120.0)
AUDIO_MAX_SOURCE_BYTES = _int_env("AUDIO_MAX_SOURCE_BYTES", 100 * 1024 * 1024)
AUDIO_TRANSCODE_CONCURRENCY = _int_env("AUDIO_TRANSCODE_CONCURRENCY", 2)
AUDIO_STATUS_TTL_SECONDS = _int_env("AUDIO_STATUS_TTL_SECONDS", 900)
AUDIO_UNAVAILABLE_TTL_SECONDS = _int_env("AUDIO_UNAVAILABLE_TTL_SECONDS", 3600)
