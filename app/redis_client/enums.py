"""Redis namespace and channel enumerations."""

from __future__ import annotations

from enum import StrEnum

__all__ = ["ChannelName", "Namespace"]


class ChannelName(StrEnum):
    """Redis pub/sub channel names used by background workers."""

    SCORE_FETCHER_TASKS = "score_fetcher_tasks"
    PROFILE_FETCHER_TASKS = "profile_fetcher_tasks"
    QUEUE_REQUEST_HANDLER_TASKS = "queue_request_handler_tasks"
    QUEUE_REQUEST_VALIDATION_TASKS = "queue_request_validation_tasks"


class Namespace(StrEnum):
    """Redis key namespaces for logical separation of data."""

    LOCK = "lock"
    RATE_LIMIT_COUNTER = "rate_limit_counter"
    OSU_CLIENT_OAUTH_TOKEN = "osu_client_oauth_token"
    OSU_USER_PROFILE = "osu_user_profile"
    CSRF_STATE = "csrf_state"
    QUEUE_REQUEST_HANDLER_TASK = "queue_request_handler_task"
    CACHED_BEATMAP = "cached_beatmap"
    CACHED_BEATMAPSET = "cached_beatmapset"
    BEATMAPSET_PREVIEW_NOT_FOUND = "beatmapset_preview_not_found"
    BEATMAPSET_PREVIEW_RATE_LIMIT = "beatmapset_preview_rate_limit"
    REQUEST_CHECK_RATE_LIMIT = "request_check_rate_limit"
    QUEUE_RULE_RATE_LIMIT = "queue_rule_rate_limit"
    QUEUE_RULE_COOLDOWN = "queue_rule_cooldown"
    RATE_LIMIT_LAST_CALL = "rate_limit_last_call"
    FAILED_IDS = "failed_ids"
    RANKED_MAP_SWEEPER_LAST_RUN = "ranked_map_sweeper_last_run"

    def hash_name(self, suffix: int | str) -> str:
        """Build a namespaced Redis key.

        Args:
            suffix:
                Unique identifier appended to the namespace.

        Returns:
        -------
            Fully-qualified Redis key string.
        """
        return f"{self.value}:{suffix}"
