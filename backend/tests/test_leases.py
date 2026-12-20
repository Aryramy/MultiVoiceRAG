"""A worker that lost its lease must not be able to write. Runs on both databases."""

import asyncio
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select, text, update

from app.db.models import Document, DocumentVersion, IngestionJob, Page, Workspace
from app.db.session import Scope
from app.ingestion.leases import LeaseLost, claim, fenced, renew


@pytest.fixture
async def scope(database):
    """A workspace with one waiting job."""
    workspace_id = uuid.uuid4()
    async with database.session(Scope(workspace_id, operator=True)) as session:
        session.add(Workspace(id=workspace_id, name="x"))
        await session.flush()
        document = Document(id=uuid.uuid4(), title="x", visibility="internal")
        session.add(document)
        await session.flush()
        version = DocumentVersion(
            id=uuid.uuid4(),
            document_id=document.id,
            kind="txt",
            state="queued",
            upload_expires_at=datetime.now(UTC),
        )
        session.add(version)
        await session.flush()
        session.add(IngestionJob(version_id=version.id))
        await session.commit()
    return Scope(workspace_id)


def page(lease, number: int) -> Page:
    return Page(
        version_id=lease.version_id, page_number=number, source="text", text="x", content_hash="x"
    )


async def expire(database, scope) -> None:
    async with database.session(scope) as session:
        await session.execute(
            update(IngestionJob).values(lease_expires_at=datetime(2020, 1, 1, tzinfo=UTC))
        )
        await session.commit()


async def state_of(database, scope):
    async with database.session(scope) as session:
        job = await session.scalar(select(IngestionJob))
        pages = (await session.scalars(select(Page.page_number).order_by(Page.page_number))).all()
        return job, pages


async def test_only_one_worker_gets_the_job(database, scope):
    async def try_claim():
        async with database.session(scope) as session:
            return await claim(session, 60)

    leases = [x for x in await asyncio.gather(*(try_claim() for _ in range(5))) if x]
    assert len(leases) == 1
    assert (leases[0].attempt, leases[0].next_page) == (1, 1)


async def test_batch_and_progress_are_saved_together(database, scope):
    async with database.session(scope) as session:
        lease = await claim(session, 60)
        async with fenced(session, lease, 60, next_page=3):
            session.add_all([page(lease, 1), page(lease, 2)])
        with pytest.raises(ZeroDivisionError):
            async with fenced(session, lease, 60, next_page=4):
                session.add(page(lease, 3))
                await session.flush()
                raise ZeroDivisionError
    job, pages = await state_of(database, scope)
    assert (job.next_page, pages) == (3, [1, 2])


async def test_stalled_worker_cannot_write_after_being_replaced(database, scope):
    async with database.session(scope) as stalled, database.session(scope) as fresh:
        old = await claim(stalled, 60)
        await expire(database, scope)
        new = await claim(fresh, 60)
        assert new.attempt == old.attempt + 1
        async with fenced(fresh, new, 60, next_page=2):
            fresh.add(page(new, 1))
        with pytest.raises(LeaseLost):
            async with fenced(stalled, old, 60, next_page=9):
                stalled.add(page(old, 8))
        with pytest.raises(LeaseLost):
            await renew(stalled, old, 60)
    job, pages = await state_of(database, scope)
    assert (job.next_page, pages, job.lease_token) == (2, [1], new.token)


async def test_expired_lease_blocks_writes_even_before_a_takeover(database, scope):
    async with database.session(scope) as session:
        lease = await claim(session, 60)
        await expire(database, scope)
        with pytest.raises(LeaseLost):
            async with fenced(session, lease, 60, next_page=2):
                session.add(page(lease, 1))
    _, pages = await state_of(database, scope)
    assert pages == []


async def test_lease_runs_out_by_itself(database, scope):
    """Uses the real database clock: no stored time is altered."""
    async with database.session(scope) as first, database.session(scope) as second:
        old = await claim(first, 1)
        assert await claim(second, 60) is None
        async with asyncio.timeout(10):
            while (new := await claim(second, 60)) is None:  # noqa: ASYNC110
                await asyncio.sleep(0.1)
        assert new.attempt == 2
        with pytest.raises(LeaseLost):
            await renew(first, old, 60)


async def test_finishing_gives_the_lease_up(database, scope):
    async with database.session(scope) as session:
        lease = await claim(session, 60)
        async with fenced(session, lease, 60, state="done"):
            pass
        assert await claim(session, 60) is None
        with pytest.raises(LeaseLost):
            await renew(session, lease, 60)
    job, _ = await state_of(database, scope)
    assert (job.state, job.lease_token, job.lease_expires_at) == ("done", None, None)


async def test_jobs_of_other_workspaces_are_not_claimed(database, scope):
    other = Scope(uuid.uuid4())
    async with database.session(other) as session:
        assert await claim(session, 60) is None


@pytest.mark.postgres
async def test_clock_moves_during_a_postgres_transaction(database, scope):
    """now() would still show the lease as valid here; clock_timestamp() does not."""
    async with database.session(scope) as session:
        lease = await claim(session, 1)
        await session.execute(text("SELECT pg_sleep(1.2)"))
        still_valid = await session.scalar(
            select(func.count())
            .select_from(IngestionJob)
            .where(IngestionJob.lease_expires_at > func.now())
        )
        assert still_valid == 1
        await session.commit()
        with pytest.raises(LeaseLost):
            await renew(session, lease, 60)


@pytest.mark.postgres
async def test_takeover_waits_for_a_save_in_progress(database, scope):
    """The save holds the row, so a takeover sees the renewed lease and gives up."""
    async with database.session(scope) as saver, database.session(scope) as taker:
        lease = await claim(saver, 1)
        async with fenced(saver, lease, 60, next_page=2):
            saver.add(page(lease, 1))
            await saver.flush()
            # Outlive the first lease, which is what others still see.
            await saver.execute(text("SELECT pg_sleep(1.2)"))
            attempt = asyncio.create_task(claim(taker, 60))
            await asyncio.sleep(0.3)
            assert not attempt.done()
        assert await attempt is None
    job, pages = await state_of(database, scope)
    assert (job.next_page, pages, job.attempts) == (2, [1], 1)
