"""Full-audio cache and transcode metrics."""

from __future__ import annotations

from prometheus_client import Counter, Histogram

audio_cache_requests_total = Counter(
    "audio_cache_requests_total",
    "Full-audio requests by cache result.",
    ["result"],
)

audio_jobs_total = Counter(
    "audio_jobs_total",
    "Full-audio preparation jobs by source and result.",
    ["source", "result"],
)

audio_transcode_duration_seconds = Histogram(
    "audio_transcode_duration_seconds",
    "Opus transcode duration in seconds.",
    buckets=[0.5, 1.0, 2.5, 5.0, 10.0, 20.0, 30.0, 60.0],
)

audio_source_bytes = Histogram(
    "audio_source_bytes",
    "Downloaded source audio size in bytes.",
    buckets=[100_000, 500_000, 1_000_000, 2_500_000, 5_000_000, 10_000_000, 25_000_000],
)
