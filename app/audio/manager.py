"""Fetch, transcode, cache, and report full beatmap audio.

BeatConnect owns the .osz and serves the source audio. This module turns that
source into a cached Ogg Opus file and reports progress while it is prepared.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from app.audio.settings import (
    AUDIO_CACHE_DIR,
    AUDIO_FETCH_TIMEOUT_SECONDS,
    AUDIO_MAX_SOURCE_BYTES,
    AUDIO_OPUS_BITRATE,
    AUDIO_STATUS_TTL_SECONDS,
    AUDIO_TRANSCODE_CONCURRENCY,
    AUDIO_TRANSCODE_TIMEOUT_SECONDS,
    AUDIO_UNAVAILABLE_TTL_SECONDS,
    BEATCONNECT_AUDIO_BASE_URL,
)
from app.exceptions import RedisLockTimeoutError
from app.observability.logging import get_logger
from app.observability.metrics.audio import (
    audio_cache_requests_total,
    audio_jobs_total,
    audio_source_bytes,
    audio_transcode_duration_seconds,
)

if TYPE_CHECKING:
    from app.redis_client import RedisClient

logger = get_logger(__name__)

STATUS_KEY = "audio:status:{beatmapset_id}"
LOCK_KEY = "audio:lock:{beatmapset_id}"
USER_AGENT = "graveboards-audio/1.0 (+https://graveboards.net)"


class AudioUnavailableError(Exception):
    """The source audio cannot be prepared for this beatmapset."""


class AudioManager:
    """Owns the full-audio cache, background jobs, and status records."""

    def __init__(
        self,
        rc: RedisClient,
        *,
        cache_dir: Path | str | None = None,
        base_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._rc = rc
        self._base_url = (base_url or BEATCONNECT_AUDIO_BASE_URL).rstrip("/")
        self._transport = transport
        self._cache_dir = Path(cache_dir or AUDIO_CACHE_DIR)
        self._tmp_dir = self._cache_dir / ".tmp"
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._tmp_dir.mkdir(parents=True, exist_ok=True)
        self._semaphore = asyncio.Semaphore(AUDIO_TRANSCODE_CONCURRENCY)
        self._tasks: set[asyncio.Task[Any]] = set()

    def cache_path(self, beatmapset_id: int) -> Path:
        """Return the cached Ogg Opus path for a beatmapset."""
        return self._cache_dir / f"{beatmapset_id}.ogg"

    def is_cached(self, beatmapset_id: int) -> bool:
        """Return whether a non-empty audio file is already cached."""
        path = self.cache_path(beatmapset_id)
        return path.is_file() and path.stat().st_size > 0

    def status_url(self, beatmapset_id: int) -> str:
        """Return the public URL of the audio file."""
        return f"/api/v1/beatmapsets/{beatmapset_id}/audio"

    async def get_status(self, beatmapset_id: int) -> dict[str, Any]:
        """Return the current preparation state for a beatmapset."""
        if self.is_cached(beatmapset_id):
            return {"state": "ready", "url": self.status_url(beatmapset_id)}

        raw = await self._rc.hgetall(STATUS_KEY.format(beatmapset_id=beatmapset_id))
        status = {str(key): str(value) for key, value in (raw or {}).items()}
        if not status or status.get("state") == "ready":
            return {"state": "idle"}
        return status

    async def request(self, beatmapset_id: int, beatmap_id: int) -> dict[str, Any]:
        """Return the current state, starting a preparation job if needed."""
        if self.is_cached(beatmapset_id):
            audio_cache_requests_total.labels(result="hit").inc()
            return await self.get_status(beatmapset_id)

        status = await self.get_status(beatmapset_id)
        if status["state"] == "pending":
            audio_cache_requests_total.labels(result="pending").inc()
            return status
        if status["state"] == "unavailable":
            audio_cache_requests_total.labels(result="unavailable").inc()
            return status

        source = await self._beatconnect_source(beatmapset_id)
        if source == "unavailable":
            await self._set_status(
                beatmapset_id,
                "unavailable",
                source=source,
                reason="beatconnect_unavailable",
            )
            audio_cache_requests_total.labels(result="unavailable").inc()
            return await self.get_status(beatmapset_id)

        await self._set_status(
            beatmapset_id,
            "pending",
            source=source,
            beatmap_id=beatmap_id,
        )
        task = asyncio.create_task(
            self._build(beatmapset_id, beatmap_id, source),
            name=f"audio-{beatmapset_id}",
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        audio_cache_requests_total.labels(result="miss").inc()
        return await self.get_status(beatmapset_id)

    async def _build(self, beatmapset_id: int, beatmap_id: int, source: str) -> None:
        try:
            async with self._rc.lock_ctx(
                LOCK_KEY.format(beatmapset_id=beatmapset_id),
                expiry=300,
                timeout=30,
            ):
                if self.is_cached(beatmapset_id):
                    await self._set_status(beatmapset_id, "ready", source=source)
                    return

                async with self._semaphore:
                    await self._fetch_and_transcode(beatmapset_id, beatmap_id, source)

                await self._set_status(beatmapset_id, "ready", source=source)
                audio_jobs_total.labels(source=source, result="success").inc()
        except RedisLockTimeoutError:
            logger.warning(f"Audio lock timed out for beatmapset {beatmapset_id}")
        except AudioUnavailableError as exc:
            logger.warning(f"Audio unavailable for beatmapset {beatmapset_id}: {exc}")
            await self._set_status(beatmapset_id, "unavailable", source=source, reason=str(exc))
            audio_jobs_total.labels(source=source, result="failure").inc()
        except Exception:
            logger.exception(f"Audio preparation failed for beatmapset {beatmapset_id}")
            await self._set_status(
                beatmapset_id, "unavailable", source=source, reason="preparation_failed"
            )
            audio_jobs_total.labels(source=source, result="failure").inc()

    async def _fetch_and_transcode(self, beatmapset_id: int, beatmap_id: int, source: str) -> None:
        source_path = self._tmp_dir / f"{beatmapset_id}.source"
        output_path = self._tmp_dir / f"{beatmapset_id}.ogg"
        try:
            await self._download(beatmapset_id, beatmap_id, source, source_path)
            await self._transcode(source_path, output_path)
            output_path.replace(self.cache_path(beatmapset_id))
        finally:
            source_path.unlink(missing_ok=True)
            output_path.unlink(missing_ok=True)

    async def _download(
        self,
        beatmapset_id: int,
        beatmap_id: int,
        source: str,
        destination: Path,
    ) -> None:
        params = {"cached_only": 1} if source == "beatconnect-cache" else None
        url = f"{self._base_url}/audio/{beatmapset_id}/{beatmap_id}/"
        timeout = httpx.Timeout(
            connect=10.0,
            read=AUDIO_FETCH_TIMEOUT_SECONDS,
            write=30.0,
            pool=10.0,
        )

        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            transport=self._transport,
        ) as client:
            async with client.stream(
                "GET",
                url,
                params=params,
                headers={"User-Agent": USER_AGENT},
            ) as response:
                if response.status_code == 404:
                    raise AudioUnavailableError("beatconnect_not_cached")
                response.raise_for_status()

                total = 0
                with destination.open("wb") as file:
                    async for chunk in response.aiter_bytes(64 * 1024):
                        total += len(chunk)
                        if total > AUDIO_MAX_SOURCE_BYTES:
                            raise AudioUnavailableError("source_too_large")
                        file.write(chunk)

        if total == 0:
            raise AudioUnavailableError("empty_source")
        audio_source_bytes.observe(total)

    async def _transcode(self, source: Path, destination: Path) -> None:
        command = [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(source),
            "-map",
            "0:a:0",
            "-vn",
            "-map_metadata",
            "-1",
            "-c:a",
            "libopus",
            "-b:a",
            AUDIO_OPUS_BITRATE,
            "-vbr",
            "on",
            "-compression_level",
            "10",
            "-f",
            "ogg",
            str(destination),
        ]

        started = time.perf_counter()
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(
                process.communicate(),
                timeout=AUDIO_TRANSCODE_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            process.kill()
            await process.wait()
            raise AudioUnavailableError("transcode_timeout") from None

        if process.returncode != 0:
            logger.warning(f"ffmpeg failed: {stderr.decode(errors='replace')[-400:]}")
            raise AudioUnavailableError("transcode_failed")

        audio_transcode_duration_seconds.observe(time.perf_counter() - started)

    async def _beatconnect_source(self, beatmapset_id: int) -> str:
        """Return beatconnect-cache, beatconnect-download, unavailable, or unknown."""
        url = f"{self._base_url}/api/beatmapset/{beatmapset_id}/cache/"

        try:
            async with httpx.AsyncClient(
                timeout=5.0,
                follow_redirects=True,
                transport=self._transport,
            ) as client:
                response = await client.get(url, headers={"User-Agent": USER_AGENT})
        except httpx.HTTPError:
            return "unknown"

        if response.status_code == 404:
            try:
                data = response.json()
            except ValueError:
                return "unknown"
            return "unavailable" if data.get("success") is False else "unknown"

        if response.status_code != 200:
            return "unknown"

        try:
            data = response.json()
        except ValueError:
            return "unknown"

        if data.get("dmca_removed"):
            return "unavailable"
        return "beatconnect-cache" if data.get("cached") else "beatconnect-download"

    async def _set_status(
        self,
        beatmapset_id: int,
        state: str,
        *,
        source: str | None = None,
        reason: str | None = None,
        beatmap_id: int | None = None,
    ) -> None:
        key = STATUS_KEY.format(beatmapset_id=beatmapset_id)
        payload = {"state": state, "updated_at": str(int(time.time()))}
        if source is not None:
            payload["source"] = source
        if reason is not None:
            payload["reason"] = reason
        if beatmap_id is not None:
            payload["beatmap_id"] = str(beatmap_id)

        await self._rc.hset(key, mapping=payload)
        ttl = AUDIO_UNAVAILABLE_TTL_SECONDS if state == "unavailable" else AUDIO_STATUS_TTL_SECONDS
        await self._rc.expire(key, ttl)

    async def shutdown(self) -> None:
        """Cancel in-flight preparation tasks."""
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
