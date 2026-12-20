"""Time-limited ownership of ingestion jobs.

A worker that stalls past its lease can wake up after another has taken the job over. Every
write it then tries must fail, so each batch is saved inside `fenced`, never directly.
"""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta

from fastapi_users_db_sqlalchemy.generics import TIMESTAMPAware
from sqlalchemy import ColumnElement, and_, func, literal_column, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import IngestionJob, JobState


class LeaseLost(RuntimeError):
    """Another worker owns the job now, or may take it at any moment. Stop working on it."""


@dataclass(frozen=True)
class Lease:
    job_id: uuid.UUID
    version_id: uuid.UUID
    token: uuid.UUID
    # Rises with every claim. Vectors carry it, because Qdrant cannot check a lease.
    attempt: int
    next_page: int


def _clock(session: AsyncSession, plus_seconds: int = 0) -> ColumnElement:
    """The database's time now, so workers with different clocks agree.

    PostgreSQL's now() stays at the start of the transaction, which would let a stalled one pass.
    """
    if session.get_bind().dialect.name == "postgresql":
        return func.clock_timestamp() + timedelta(seconds=plus_seconds)
    # Matches how SQLAlchemy stores times in SQLite, so plain text comparison is correct.
    return literal_column(
        f"(strftime('%Y-%m-%d %H:%M:%f', 'now', '{int(plus_seconds):+d} seconds') || '000')",
        TIMESTAMPAware(timezone=True),
    )


async def claim(session: AsyncSession, seconds: int) -> Lease | None:
    """Take the oldest job that is waiting or whose worker went silent. Commits."""
    free = or_(
        IngestionJob.state == JobState.QUEUED.value,
        and_(
            IngestionJob.state == JobState.RUNNING.value,
            IngestionJob.lease_expires_at <= _clock(session),
        ),
    )
    waiting = (
        await session.scalars(
            select(IngestionJob.id)
            .where(free)
            .order_by(IngestionJob.created_at, IngestionJob.id)
            .limit(10)
        )
    ).all()
    # Ends the read, so on SQLite the update below starts fresh and waits its turn.
    await session.commit()
    for job_id in waiting:
        token = uuid.uuid4()
        taken = await session.execute(
            update(IngestionJob)
            .where(IngestionJob.id == job_id, free)
            .values(
                state=JobState.RUNNING.value,
                lease_token=token,
                lease_expires_at=_clock(session, seconds),
                attempts=IngestionJob.attempts + 1,
            )
            .execution_options(synchronize_session=False)
        )
        if taken.rowcount == 1:
            row = (
                await session.execute(
                    select(
                        IngestionJob.version_id, IngestionJob.attempts, IngestionJob.next_page
                    ).where(IngestionJob.id == job_id)
                )
            ).one()
            await session.commit()
            return Lease(job_id, row.version_id, token, row.attempts, row.next_page)
        await session.rollback()
    return None


@asynccontextmanager
async def fenced(
    session: AsyncSession, lease: Lease, seconds: int, **changes: object
) -> AsyncIterator[None]:
    """Save a batch: pages, chunks and the job's progress all commit together, or not at all.

    The job row is updated first and stays locked until the commit, so nobody can take the job
    over between the check and the writes. The lease is renewed at the same time. Pass
    `state` to finish, pause or requeue the job, which gives the lease up.
    """
    if session.in_transaction():
        raise RuntimeError("Start a batch save without an open transaction")
    keeps_lease = changes.get("state", JobState.RUNNING.value) == JobState.RUNNING.value
    saved = await session.execute(
        update(IngestionJob)
        .where(
            IngestionJob.id == lease.job_id,
            IngestionJob.state == JobState.RUNNING.value,
            IngestionJob.lease_token == lease.token,
            IngestionJob.lease_expires_at > _clock(session),
        )
        .values(
            lease_token=lease.token if keeps_lease else None,
            lease_expires_at=_clock(session, seconds) if keeps_lease else None,
            **changes,
        )
        .execution_options(synchronize_session=False)
    )
    if saved.rowcount != 1:
        await session.rollback()
        raise LeaseLost
    try:
        yield
        await session.commit()
    except BaseException:
        await session.rollback()
        raise


async def renew(session: AsyncSession, lease: Lease, seconds: int) -> None:
    """For slow steps that save nothing yet."""
    async with fenced(session, lease, seconds):
        pass
