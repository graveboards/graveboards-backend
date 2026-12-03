from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from app.database.db import PostgresqlDB


@pytest.mark.integration
@pytest.mark.asyncio
async def test_profiles_filter_by_user_id(db: PostgresqlDB, db_session: Any) -> None:
    """Profiles can be looked up by a set of user IDs."""
    from app.database.models import Profile, User

    user_ids = [10000071, 10000072, 10000073]

    for user_id in user_ids:
        await db.add(User, session=db_session, id=user_id)
        await db.add(Profile, session=db_session, user_id=user_id)

    profiles = await db.get_many(
        Profile, session=db_session, _filters={"user_id": {"in": user_ids[:2]}}
    )

    assert sorted(profile.user_id for profile in profiles) == user_ids[:2]
