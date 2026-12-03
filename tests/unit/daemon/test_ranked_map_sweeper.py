from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from sqlalchemy.dialects import postgresql

from app.daemon.services.ranked_map_sweeper import (
    DEFAULT_LOCK_RETRY_HOURS,
    RankedMapSweeper,
)
from app.exceptions import RedisLockTimeoutError
from app.redis_client import Namespace


class _AsyncSessionContext:
    """Minimal async context manager around a mock session."""

    def __init__(self, session: MagicMock) -> None:
        self._session = session

    async def __aenter__(self) -> MagicMock:
        return self._session

    async def __aexit__(self, *args: object) -> bool:
        return False


class TestRankedMapSweeper:
    """Test the periodic ranked-map sweep."""

    @pytest.fixture
    def service(self) -> RankedMapSweeper:
        return RankedMapSweeper(MagicMock(), MagicMock())

    @staticmethod
    def _http_status_error(status_code: int) -> httpx.HTTPStatusError:
        request = httpx.Request("GET", "https://osu.ppy.sh/api/v2/beatmapsets/100")
        response = httpx.Response(status_code, request=request)
        return httpx.HTTPStatusError(
            f"Client error '{status_code}'", request=request, response=response
        )

    @staticmethod
    def _osu_client(**kwargs: object) -> MagicMock:
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.get_beatmapset = AsyncMock(**kwargs)
        return client

    async def test_sweep_rejects_pending_requests_for_final_statuses(
        self, service: RankedMapSweeper
    ) -> None:
        service._get_pending_requests = AsyncMock(return_value=[(1, 100), (2, 100), (3, 200)])
        service._reject_requests = AsyncMock(return_value=2)
        osu_client = self._osu_client(
            side_effect=[
                {"ranked": 1, "status": "ranked"},
                {"ranked": 3, "status": "qualified"},
            ]
        )

        with patch(
            "app.daemon.services.ranked_map_sweeper.OsuAPIClient",
            return_value=osu_client,
        ):
            await service._sweep()

        assert osu_client.get_beatmapset.await_count == 2
        args = service._reject_requests.await_args.args
        assert args[0] == [1, 2]
        assert "status: ranked" in args[1]

    @pytest.mark.parametrize("status_code", [404, 500])
    async def test_sweep_skips_http_errors(
        self, service: RankedMapSweeper, status_code: int
    ) -> None:
        service._get_pending_requests = AsyncMock(return_value=[(1, 100)])
        service._reject_requests = AsyncMock()
        osu_client = self._osu_client(side_effect=self._http_status_error(status_code))

        with patch(
            "app.daemon.services.ranked_map_sweeper.OsuAPIClient",
            return_value=osu_client,
        ):
            await service._sweep()

        service._reject_requests.assert_not_awaited()

    async def test_sweep_skips_read_timeouts(self, service: RankedMapSweeper) -> None:
        service._get_pending_requests = AsyncMock(return_value=[(1, 100)])
        service._reject_requests = AsyncMock()
        osu_client = self._osu_client(side_effect=httpx.ReadTimeout("timed out"))

        with patch(
            "app.daemon.services.ranked_map_sweeper.OsuAPIClient",
            return_value=osu_client,
        ):
            await service._sweep()

        service._reject_requests.assert_not_awaited()

    @pytest.mark.parametrize(
        ("ranked", "rejected"),
        [
            (1, True),  # ranked
            (2, True),  # approved
            (4, True),  # loved
            (3, False),  # qualified
            (0, False),  # pending
            (-1, False),  # wip
        ],
    )
    async def test_sweep_status_filter(
        self, service: RankedMapSweeper, ranked: int, rejected: bool
    ) -> None:
        service._get_pending_requests = AsyncMock(return_value=[(1, 100)])
        service._reject_requests = AsyncMock(return_value=1)
        osu_client = self._osu_client(return_value={"ranked": ranked, "status": "test"})

        with patch(
            "app.daemon.services.ranked_map_sweeper.OsuAPIClient",
            return_value=osu_client,
        ):
            await service._sweep()

        if rejected:
            service._reject_requests.assert_awaited_once()
        else:
            service._reject_requests.assert_not_awaited()

    async def test_sweep_noops_without_pending_requests(self, service: RankedMapSweeper) -> None:
        service._get_pending_requests = AsyncMock(return_value=[])

        await service._sweep()

        service._get_pending_requests.assert_awaited_once()

    async def test_preload_schedules_immediately_without_last_run(
        self, service: RankedMapSweeper
    ) -> None:
        service._rc.get = AsyncMock(return_value=None)
        service._load_job = AsyncMock()

        await service._preload_jobs()

        instruction = service._load_job.await_args.kwargs["instruction"]
        assert instruction.execution_time is not None
        assert instruction.last_execution is None

    async def test_preload_uses_last_run(self, service: RankedMapSweeper) -> None:
        last_run = datetime.fromisoformat("2026-01-01T00:00:00+00:00")
        service._rc.get = AsyncMock(return_value=last_run.isoformat())
        service._load_job = AsyncMock()

        await service._preload_jobs()

        instruction = service._load_job.await_args.kwargs["instruction"]
        assert instruction.last_execution == last_run

    async def test_execute_job_stores_last_run_after_sweep(self, service: RankedMapSweeper) -> None:
        lock_ctx = MagicMock()
        lock_ctx.__aenter__ = AsyncMock(return_value=None)
        lock_ctx.__aexit__ = AsyncMock(return_value=False)
        service._rc.lock_ctx = MagicMock(return_value=lock_ctx)
        service._rc.set = AsyncMock()
        service._sweep = AsyncMock()

        await service._execute_job(0)

        service._sweep.assert_awaited_once()
        key, value = service._rc.set.await_args.args
        assert key == Namespace.RANKED_MAP_SWEEPER_LAST_RUN.value
        assert datetime.fromisoformat(value) is not None

    async def test_execute_job_skips_when_lock_not_acquired(
        self, service: RankedMapSweeper
    ) -> None:
        lock_ctx = MagicMock()
        lock_ctx.__aenter__ = AsyncMock(
            side_effect=RedisLockTimeoutError("ranked_map_sweeper", 0.1)
        )
        lock_ctx.__aexit__ = AsyncMock(return_value=False)
        service._rc.lock_ctx = MagicMock(return_value=lock_ctx)
        service._rc.set = AsyncMock()
        service._sweep = AsyncMock()

        await service._execute_job(0)

        service._sweep.assert_not_awaited()
        service._rc.set.assert_not_awaited()
        assert service._get_reschedule_delay_hours(0) == DEFAULT_LOCK_RETRY_HOURS

    async def test_execute_job_runs_sweep_under_lock(self, service: RankedMapSweeper) -> None:
        lock_ctx = MagicMock()
        lock_ctx.__aenter__ = AsyncMock(return_value=None)
        lock_ctx.__aexit__ = AsyncMock(return_value=False)
        service._rc.lock_ctx = MagicMock(return_value=lock_ctx)
        service._rc.set = AsyncMock()
        service._sweep = AsyncMock()

        await service._execute_job(0)

        service._sweep.assert_awaited_once()

    async def test_pending_query_respects_queue_toggle(self, service: RankedMapSweeper) -> None:
        session = MagicMock()
        result = MagicMock()
        result.all.return_value = [(1, 100)]
        session.execute = AsyncMock(return_value=result)
        service._db.session = MagicMock(return_value=_AsyncSessionContext(session))

        rows = await service._get_pending_requests()

        stmt = session.execute.await_args.args[0]
        sql = str(
            stmt.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )
        )
        assert rows == [(1, 100)]
        assert "requests.status = 0" in sql
        assert "queues.auto_reject_ranked IS true" in sql

    async def test_reject_requests_only_updates_pending(self, service: RankedMapSweeper) -> None:
        session = MagicMock()
        result = MagicMock()
        result.scalars.return_value.all.return_value = [1, 2]
        session.execute = AsyncMock(return_value=result)
        service._db.session = MagicMock(return_value=_AsyncSessionContext(session))

        count = await service._reject_requests([1, 2], "reason")

        stmt = session.execute.await_args.args[0]
        sql = str(
            stmt.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )
        )
        assert count == 2
        assert "requests.status = 0" in sql
        assert "requests.id IN (1, 2)" in sql
