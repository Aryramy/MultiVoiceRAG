"""Runs migrations on SQLite or PostgreSQL.

On PostgreSQL, use the owner account in VR_MIGRATION_DATABASE_URL, and name the app's own
restricted role in VR_DB_APP_ROLE.
"""

import asyncio
import os

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import Settings
from app.db.models import Base


def migrate(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        render_as_batch=connection.dialect.name == "sqlite",
        compare_type=False,
    )
    with context.begin_transaction():
        context.run_migrations()


async def main() -> None:
    url = os.environ.get("VR_MIGRATION_DATABASE_URL")
    if not url:
        settings = Settings()
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        url = settings.database_url
    engine = create_async_engine(url)
    async with engine.connect() as connection:
        await connection.run_sync(migrate)
        await connection.commit()
    await engine.dispose()


asyncio.run(main())
