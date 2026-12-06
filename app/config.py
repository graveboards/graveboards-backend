"""Application configuration loaded from environment variables and YAML."""

from __future__ import annotations

import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic_settings.sources import YamlConfigSettingsSource

from .enums import Env

if TYPE_CHECKING:
    from collections.abc import Iterator

_SECURITY_ENABLED_OVERRIDE: ContextVar[bool | None] = ContextVar(
    "security_enabled_override", default=None
)

_bootstrap_yaml_file: str = "config/bootstrap.yaml"


@dataclass(frozen=True)
class ServiceSettings:
    """Runtime configuration for a daemon service.

    Attributes:
        enabled:
            Whether the service should be registered and run by the daemon.
        interval_hours:
            Interval between successive job executions for interval-driven
            services, in hours. ``None`` for event-driven services that run
            on demand rather than on a fixed schedule.
    """

    enabled: bool = True
    interval_hours: float | None = None
    request_spacing_seconds: float | None = None
    fetch_concurrency: int | None = None


def _parse_bool_env(name: str, default: bool) -> bool:
    """Parse a boolean environment variable.

    Args:
        name:
            Environment variable name.
        default:
            Fallback value when the variable is unset.

    Returns:
        The parsed boolean value.
    """
    return os.getenv(name, "true" if default else "false").lower() in ("true", "1", "yes")


def _parse_float_env(name: str, default: float) -> float:
    """Parse a float environment variable.

    Args:
        name:
            Environment variable name.
        default:
            Fallback value when the variable is unset.

    Returns:
        The parsed float value.

    Raises:
        ValueError: If the variable cannot be parsed as a number.
    """
    raw = os.getenv(name, str(default))
    try:
        return float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number, got {raw!r}") from None


def _parse_int_env(name: str, default: int) -> int:
    """Parse an integer environment variable.

    Args:
        name:
            Environment variable name.
        default:
            Fallback value when the variable is unset.

    Returns:
        The parsed integer value.

    Raises:
        ValueError: If the variable cannot be parsed as an integer.
    """
    raw = os.getenv(name, str(default))
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from None


class QueueConfig(BaseSettings):
    """Configuration for a queue.

    Attributes:
        name:
            The queue name.
        description:
            The queue description.
        user_id:
            The user ID associated with the queue.
    """

    model_config = SettingsConfigDict(extra="ignore")

    name: str = "Graveboards Queue"
    description: str = "Master queue for beatmaps to receive leaderboards"
    user_id: int = 0


class UserConfig(BaseSettings):
    """Configuration for an initial user.

    Attributes:
        user_id:
            The user ID.
        roles:
            The user roles.
        generate_api_key:
            Whether to generate an API key for the user.
        enable_score_fetcher:
            Whether to enable the score fetcher for the user.
    """

    model_config = SettingsConfigDict(extra="ignore")

    user_id: int
    roles: list[str] = ["admin"]
    generate_api_key: bool = True
    enable_score_fetcher: bool = True


class BootstrapConfig(BaseSettings):
    """Configuration for the bootstrap process.

    Attributes:
        master_queue:
            The master queue configuration.
        extra_queues:
            Additional queue configurations.
        initial_users:
            Initial user configurations.
        initial_roles:
            Initial role configurations.
        setup_steps:
            The setup steps to run.
    """

    model_config = SettingsConfigDict(
        yaml_file="config/bootstrap.yaml", yaml_file_encoding="utf-8", extra="ignore"
    )

    master_queue: QueueConfig = QueueConfig()
    extra_queues: list[QueueConfig] = []
    initial_users: list[UserConfig] = []
    initial_roles: list[str] = ["admin"]
    setup_steps: list[str] = [
        "seed_roles",
        "seed_users",
        "seed_api_keys",
        "seed_queues",
    ]

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings,
        env_settings,
        dotenv_settings,
        file_secret_settings,
    ):
        """Customize the settings sources for the bootstrap configuration.

        Args:
            settings_cls:
                The settings class.
            init_settings:
                The init settings.
            env_settings:
                The environment settings.
            dotenv_settings:
                The dotenv settings.
            file_secret_settings:
                The file secret settings.

        Returns:
            The customized settings sources.
        """
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            YamlConfigSettingsSource(settings_cls, yaml_file=_bootstrap_yaml_file),
            file_secret_settings,
        )


class Config:
    """Application configuration loaded from environment variables."""

    # Global minimum seconds between any two outbound osu! API requests.
    OSU_API_MIN_INTERVAL_SECONDS: float = 2.0

    def __init__(self) -> None:
        load_dotenv()
        self.ENV = Env(os.getenv("ENV", "prod").lower())
        self.DEBUG = os.getenv("DEBUG", "false").lower() in ("true", "1", "yes")
        self.DISABLE_SECURITY = os.getenv("DISABLE_SECURITY", "false").lower() in (
            "true",
            "1",
            "yes",
        )
        self.DEBUG_API_KEY = os.getenv("DEBUG_API_KEY")
        self.DEV_ADMIN_USER_ID = int(os.getenv("DEV_ADMIN_USER_ID", "1"))
        self.DEV_USER_ID = int(os.getenv("DEV_USER_ID", "2"))

        # Global minimum seconds between any two outbound osu! API requests,
        # enforced across every OsuAPIClient/transport instance in-process.
        # Defaults to 1 request per 2 seconds.
        self.OSU_API_MIN_INTERVAL_SECONDS = _parse_float_env(
            "OSU_API_MIN_INTERVAL_SECONDS", self.OSU_API_MIN_INTERVAL_SECONDS
        )

        self.SERVICES = {
            "profile_fetcher": ServiceSettings(
                enabled=_parse_bool_env("SERVICES_PROFILE_FETCHER_ENABLED", True),
                interval_hours=_parse_float_env("SERVICES_PROFILE_FETCHER_INTERVAL_HOURS", 168.0),
                request_spacing_seconds=_parse_float_env(
                    "SERVICES_PROFILE_FETCHER_REQUEST_SPACING_SECONDS", 60.0
                ),
                fetch_concurrency=_parse_int_env("SERVICES_PROFILE_FETCHER_FETCH_CONCURRENCY", 1),
            ),
            "score_fetcher": ServiceSettings(
                enabled=_parse_bool_env("SERVICES_SCORE_FETCHER_ENABLED", True),
                interval_hours=_parse_float_env("SERVICES_SCORE_FETCHER_INTERVAL_HOURS", 24.0),
            ),
            "queue_request_handler": ServiceSettings(
                enabled=_parse_bool_env("SERVICES_QUEUE_REQUEST_HANDLER_ENABLED", True),
            ),
            "rule_validation": ServiceSettings(
                enabled=_parse_bool_env("SERVICES_RULE_VALIDATION_ENABLED", True),
            ),
            "ranked_map_sweeper": ServiceSettings(
                enabled=_parse_bool_env("SERVICES_RANKED_MAP_SWEEPER_ENABLED", True),
                interval_hours=_parse_float_env("SERVICES_RANKED_MAP_SWEEPER_INTERVAL_HOURS", 6.0),
            ),
        }

        self.PROJECT_ROOT = Path(__file__).resolve().parents[1]
        self.SPEC_DIR = str(Path("api/v1/spec").resolve())
        self.OPENAPI_ENTRYPOINT = Path(self.SPEC_DIR) / "openapi.yaml"
        self.INSTANCE_DIR = str(Path("instance").resolve())
        self.CACHE_FILE = Path(self.INSTANCE_DIR) / ".spec_cache.pkl"
        self.LOGS_DIR = Path(self.INSTANCE_DIR) / "logs"
        self.AUDIO_CACHE_DIR = Path(
            os.getenv("AUDIO_CACHE_DIR", str(Path(self.INSTANCE_DIR) / "audio"))
        )
        self.AUDIO_TMP_DIR = self.AUDIO_CACHE_DIR / ".tmp"
        self.BEATCONNECT_AUDIO_BASE_URL = os.getenv(
            "BEATCONNECT_AUDIO_BASE_URL", "https://beatconnect.io"
        ).rstrip("/")
        self.FULL_AUDIO_ENABLED = _parse_bool_env("FULL_AUDIO_ENABLED", True)
        self.AUDIO_OPUS_BITRATE = os.getenv("AUDIO_OPUS_BITRATE", "64k")
        self.AUDIO_FETCH_TIMEOUT_SECONDS = _parse_float_env("AUDIO_FETCH_TIMEOUT_SECONDS", 300.0)
        self.AUDIO_TRANSCODE_TIMEOUT_SECONDS = _parse_float_env(
            "AUDIO_TRANSCODE_TIMEOUT_SECONDS", 120.0
        )
        self.AUDIO_MAX_SOURCE_BYTES = _parse_int_env("AUDIO_MAX_SOURCE_BYTES", 100 * 1024 * 1024)
        self.AUDIO_TRANSCODE_CONCURRENCY = _parse_int_env("AUDIO_TRANSCODE_CONCURRENCY", 2)
        self.AUDIO_STATUS_TTL_SECONDS = _parse_int_env("AUDIO_STATUS_TTL_SECONDS", 900)
        self.AUDIO_UNAVAILABLE_TTL_SECONDS = _parse_int_env("AUDIO_UNAVAILABLE_TTL_SECONDS", 3600)
        self.API_BASE_PATH = "api/v1/"
        self.DEFAULT_MODULE_NAME = "api.v1"

        self.FRONTEND_BASE_URL = os.getenv("BASE_URL", "http://localhost:3000")
        self.JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY")
        self.JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")

        if not self.JWT_SECRET_KEY:
            raise ValueError("JWT_SECRET_KEY must be provided in .env")

        self.POSTGRESQL_CONFIGURATION = {
            "drivername": "postgresql+asyncpg",
            "host": os.getenv("POSTGRESQL_HOST"),
            "port": os.getenv("POSTGRESQL_PORT"),
            "username": os.getenv("POSTGRESQL_USERNAME"),
            "password": os.getenv("POSTGRESQL_PASSWORD"),
            "database": os.getenv("POSTGRESQL_DATABASE"),
        }

        self.REDIS_CONFIGURATION = {
            "host": os.getenv("REDIS_HOST"),
            "port": os.getenv("REDIS_PORT"),
            "username": os.getenv("REDIS_USERNAME"),
            "password": os.getenv("REDIS_PASSWORD"),
            "db": os.getenv("REDIS_DB"),
            "decode_responses": True,
            "protocol": 3,
        }

        self.OAUTH_CONFIGURATION = {
            "client_id": os.getenv("OSU_CLIENT_ID"),
            "client_secret": os.getenv("OSU_CLIENT_SECRET"),
            "redirect_uri": self.FRONTEND_BASE_URL + "/callback",
            "authorize_url": "https://osu.ppy.sh/oauth/authorize",
            "token_endpoint": "https://osu.ppy.sh/oauth/token",
            "token_endpoint_auth_method": "client_secret_basic",
        }

        self.TEST_POSTGRESQL_CONFIGURATION = {
            "drivername": "postgresql+asyncpg",
            "host": os.getenv("TEST_POSTGRESQL_HOST", os.getenv("POSTGRESQL_HOST")),
            "port": os.getenv("TEST_POSTGRESQL_PORT", os.getenv("POSTGRESQL_PORT")),
            "username": os.getenv("TEST_POSTGRESQL_USERNAME", os.getenv("POSTGRESQL_USERNAME")),
            "password": os.getenv("TEST_POSTGRESQL_PASSWORD", os.getenv("POSTGRESQL_PASSWORD")),
            "database": os.getenv(
                "TEST_POSTGRESQL_DATABASE", os.getenv("POSTGRESQL_DATABASE") + "_test"
            ),
        }

        self.TEST_REDIS_CONFIGURATION = {
            "host": os.getenv("TEST_REDIS_HOST", os.getenv("REDIS_HOST")),
            "port": os.getenv("TEST_REDIS_PORT", os.getenv("REDIS_PORT")),
            "username": os.getenv("TEST_REDIS_USERNAME", os.getenv("REDIS_USERNAME")),
            "password": os.getenv("TEST_REDIS_PASSWORD", os.getenv("REDIS_PASSWORD")),
            "db": int(os.getenv("TEST_REDIS_DB", os.getenv("REDIS_DB", "1"))),
            "decode_responses": True,
            "protocol": 3,
        }

    @property
    def bootstrap(self) -> BootstrapConfig:
        """Get the bootstrap configuration.

        Returns:
            The bootstrap configuration.
        """
        global _bootstrap_yaml_file
        _bootstrap_yaml_file = (
            "config/bootstrap.test.yaml" if self.ENV == Env.TEST else "config/bootstrap.yaml"
        )
        return BootstrapConfig(_env_file=None)


CONFIG = Config()


def get_security_enabled() -> bool:
    """Return whether runtime security checks should be enforced."""
    override = _SECURITY_ENABLED_OVERRIDE.get()
    if override is not None:
        return override

    return os.getenv("DISABLE_SECURITY", "false").lower() not in ("true", "1", "yes")


@contextmanager
def override_security_enabled(enabled: bool) -> Iterator[None]:
    """Temporarily override runtime security enforcement."""
    token = _SECURITY_ENABLED_OVERRIDE.set(enabled)
    try:
        yield
    finally:
        _SECURITY_ENABLED_OVERRIDE.reset(token)


ENV = CONFIG.ENV
DEBUG = CONFIG.DEBUG
DISABLE_SECURITY = CONFIG.DISABLE_SECURITY
DEBUG_API_KEY = CONFIG.DEBUG_API_KEY
DEV_ADMIN_USER_ID = CONFIG.DEV_ADMIN_USER_ID
DEV_USER_ID = CONFIG.DEV_USER_ID
SERVICES = CONFIG.SERVICES
PROJECT_ROOT = CONFIG.PROJECT_ROOT
SPEC_DIR = CONFIG.SPEC_DIR
OPENAPI_ENTRYPOINT = CONFIG.OPENAPI_ENTRYPOINT
INSTANCE_DIR = CONFIG.INSTANCE_DIR
CACHE_FILE = CONFIG.CACHE_FILE
LOGS_DIR = CONFIG.LOGS_DIR
AUDIO_CACHE_DIR = CONFIG.AUDIO_CACHE_DIR
AUDIO_TMP_DIR = CONFIG.AUDIO_TMP_DIR
BEATCONNECT_AUDIO_BASE_URL = CONFIG.BEATCONNECT_AUDIO_BASE_URL
FULL_AUDIO_ENABLED = CONFIG.FULL_AUDIO_ENABLED
AUDIO_OPUS_BITRATE = CONFIG.AUDIO_OPUS_BITRATE
AUDIO_FETCH_TIMEOUT_SECONDS = CONFIG.AUDIO_FETCH_TIMEOUT_SECONDS
AUDIO_TRANSCODE_TIMEOUT_SECONDS = CONFIG.AUDIO_TRANSCODE_TIMEOUT_SECONDS
AUDIO_MAX_SOURCE_BYTES = CONFIG.AUDIO_MAX_SOURCE_BYTES
AUDIO_TRANSCODE_CONCURRENCY = CONFIG.AUDIO_TRANSCODE_CONCURRENCY
AUDIO_STATUS_TTL_SECONDS = CONFIG.AUDIO_STATUS_TTL_SECONDS
AUDIO_UNAVAILABLE_TTL_SECONDS = CONFIG.AUDIO_UNAVAILABLE_TTL_SECONDS
API_BASE_PATH = CONFIG.API_BASE_PATH
DEFAULT_MODULE_NAME = CONFIG.DEFAULT_MODULE_NAME
FRONTEND_BASE_URL = CONFIG.FRONTEND_BASE_URL
JWT_SECRET_KEY = CONFIG.JWT_SECRET_KEY
JWT_ALGORITHM = CONFIG.JWT_ALGORITHM
POSTGRESQL_CONFIGURATION = CONFIG.POSTGRESQL_CONFIGURATION
REDIS_CONFIGURATION = CONFIG.REDIS_CONFIGURATION
OAUTH_CONFIGURATION = CONFIG.OAUTH_CONFIGURATION
TEST_POSTGRESQL_CONFIGURATION = CONFIG.TEST_POSTGRESQL_CONFIGURATION
TEST_REDIS_CONFIGURATION = CONFIG.TEST_REDIS_CONFIGURATION
