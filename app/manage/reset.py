from __future__ import annotations

import sys

from app.bootstrap import SetupRunner
from app.config import CONFIG
from app.database import PostgresqlDB, db_lifespan
from app.database.migrations import stamp
from app.database.seeding import SeedTarget
from app.observability.logging import get_logger

from .seed import cmd_seed


@db_lifespan
async def cmd_reset(
    db: PostgresqlDB, seed_target: SeedTarget | None = None, force: bool = False
) -> None:
    if not force:
        response = input("This will drop all tables and reset the database. Continue? [y/N]: ")
        if response.lower() not in ("y", "yes"):
            print("Aborted.")
            sys.exit(0)

    logger = get_logger(__name__)
    steps = 2 if not seed_target else 3

    await db.recreate_database()
    # create_all leaves no alembic revision, so the next startup would try to apply
    # migrations over tables that already exist and fail.
    stamp("head", purge=True)
    logger.info(f"(1/{steps}) Database cleared")

    runner = SetupRunner(CONFIG.bootstrap, db=db)
    await runner.run(steps=["seed_roles", "seed_users", "seed_api_keys", "seed_queues"])
    logger.info(f"(2/{steps}) Database set-up")

    if seed_target:
        # cmd_seed is wrapped by db_lifespan, which supplies its own session; passing
        # `db` here made it the seed target.
        await cmd_seed(seed_target)
        logger.info(f"(3/{steps}) Database seeded")

    await db.reset_sequences()
