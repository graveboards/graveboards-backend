"""Database adapters for integration tests that need real rows.

Keep this module named WITHOUT a `test_` prefix so pytest never collects it.
Import from tests as:  from tests._helpers.db import SessionDB
"""

from __future__ import annotations

from typing import Any

from app.database.crud.r import _R
from app.database.models import ModelClass

from .mocks import MockSession


class SessionDB:
    """Adapts a transaction-scoped session to the database surface handlers use."""

    def __init__(self, session: Any) -> None:
        self._session = session

    def session(self) -> MockSession:
        return MockSession(self._session)

    async def get(self, model: Any, **kwargs: Any) -> Any:
        return await _R._get_instance(ModelClass.from_model(model), self._session, **kwargs)

    async def get_many(self, model: Any, **kwargs: Any) -> Any:
        return await _R._get_instances(ModelClass.from_model(model), self._session, **kwargs)
