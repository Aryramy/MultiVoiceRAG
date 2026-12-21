"""The deletion ledger: bounded retries, waiting for a running job, and replay after a restore.
Runs on both databases."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update

from app.db.models import DeletionLedger, Document, DocumentVersion, IngestionJob, Page
from app.db.session import Scope
from app.ingestion.deletion import BACKOFF_MINUTES, MAX_ATTEMPTS, request_document_deletion
from tests.ingestion_support import job_and_version, new_workspace, queue_file
from tests.test_worker import ENGLISH_PAGE, run_all, stored


async def delete_document(ingestion, workspace_id, document_id) -> None:
    async with ingestion.database.session(Scope(workspace_id)) as session:
        document = await session.scalar(select(Document).where(Document.id == document_id))
        await request_document_deletion(session, document, None)
        await session.commit()


async def ledger(ingestion, workspace_id) -> dict[str, DeletionLedger]:
    async with ingestion.database.session(Scope(workspace_id)) as session:
        return {e.target_type: e for e in await session.scalars(select(DeletionLedger))}


async def make_due(ingestion, workspace_id) -> None:
    """As if the wait before the next retry had passed."""
    async with ingestion.database.session(Scope(workspace_id)) as session:
        await session.execute(
            update(DeletionLedger).values(next_retry_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()


async def test_failures_are_retried_a_bounded_number_of_times(ingestion, monkeypatch):
    workspace_id = await new_workspace(ingestion.database)
    document_id, version_id = await queue_file(
        ingestion.database, ingestion.files, workspace_id, ENGLISH_PAGE.encode(), "txt"
    )
    await run_all(ingestion, workspace_id)
    await delete_document(ingestion, workspace_id, document_id)

    async def broken(key):
        raise OSError("disk unavailable")

    monkeypatch.setattr(ingestion.files, "delete", broken)
    deleter = ingestion.worker.deleter
    await deleter.run_workspace(workspace_id)
    entry = (await ledger(ingestion, workspace_id))["version"]
    assert (entry.attempts, entry.last_error, entry.completed_at) == (1, "file_store_failed", None)
    wait = entry.next_retry_at - datetime.now(UTC)
    assert timedelta(seconds=BACKOFF_MINUTES[0] * 60 - 5) < wait <= timedelta(minutes=1)
    # Not due yet, so nothing happens.
    await deleter.run_workspace(workspace_id)
    assert (await ledger(ingestion, workspace_id))["version"].attempts == 1

    for _ in range(MAX_ATTEMPTS):
        await make_due(ingestion, workspace_id)
        await deleter.run_workspace(workspace_id)
    entry = (await ledger(ingestion, workspace_id))["version"]
    # Stuck: retried no more by itself.
    assert (entry.attempts, entry.completed_at) == (MAX_ATTEMPTS, None)
    # The vectors and text went on the first try; only the file is left.
    pages, chunks, points = await stored(ingestion, workspace_id, version_id)
    assert (pages, chunks, points) == ([], [], [])
    assert sum(BACKOFF_MINUTES) < 24 * 60

    # Replaying, as after a restore or once the disk is back, finishes it.
    monkeypatch.undo()
    await deleter.run_workspace(workspace_id, replay=True)
    entries = await ledger(ingestion, workspace_id)
    assert all(e.completed_at for e in entries.values())
    assert not ingestion.files.local_path(f"{workspace_id}/{version_id}").exists()


async def test_deletion_waits_for_a_running_job_and_removes_what_it_wrote(ingestion):
    workspace_id = await new_workspace(ingestion.database)
    text = (ENGLISH_PAGE * 60).encode()
    document_id, version_id = await queue_file(
        ingestion.database, ingestion.files, workspace_id, text, "txt"
    )
    # One batch saved, then the worker stops with its lease still live.
    await ingestion.worker.run_workspace(workspace_id, max_batches=1)
    _, _, written = await stored(ingestion, workspace_id, version_id)
    assert written
    await delete_document(ingestion, workspace_id, document_id)

    await ingestion.worker.deleter.run_workspace(workspace_id)
    entry = (await ledger(ingestion, workspace_id))["version"]
    # Waiting is not a failure.
    assert (entry.attempts, entry.completed_at) == (0, None) and entry.next_retry_at

    # The worker's lease runs out; the next claim sees the deletion and stops the job.
    async with ingestion.database.session(Scope(workspace_id)) as session:
        await session.execute(
            update(IngestionJob).values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()
    await run_all(ingestion, workspace_id)
    job, _ = await job_and_version(ingestion.database, workspace_id, version_id)
    assert (job.state, job.error_code) == ("failed", "deleted")

    await make_due(ingestion, workspace_id)
    await ingestion.worker.deleter.run_workspace(workspace_id)
    assert all(e.completed_at for e in (await ledger(ingestion, workspace_id)).values())
    pages, chunks, points = await stored(ingestion, workspace_id, version_id)
    assert (pages, chunks, points) == ([], [], [])


async def test_replay_repeats_finished_deletions_safely(ingestion):
    workspace_id = await new_workspace(ingestion.database)
    document_id, version_id = await queue_file(
        ingestion.database, ingestion.files, workspace_id, ENGLISH_PAGE.encode(), "txt"
    )
    await run_all(ingestion, workspace_id)
    await delete_document(ingestion, workspace_id, document_id)
    await ingestion.worker.deleter.run_workspace(workspace_id)

    # A restored backup brings the rows and the file back; the ledger is kept apart from it.
    async with ingestion.database.session(Scope(workspace_id)) as session:
        session.add(Document(id=document_id, title="back", visibility="internal"))
        await session.flush()
        session.add(
            DocumentVersion(
                id=version_id,
                document_id=document_id,
                kind="txt",
                state="superseded",
                upload_expires_at=datetime.now(UTC),
                storage_key=f"{workspace_id}/{version_id}",
            )
        )
        await session.commit()
    ingestion.files.local_path(f"{workspace_id}/{version_id}").write_bytes(b"restored")

    assert await ingestion.worker.deleter.run_workspace(workspace_id, replay=True) == 2
    assert not ingestion.files.local_path(f"{workspace_id}/{version_id}").exists()
    async with ingestion.database.session(Scope(workspace_id)) as session:
        assert (await session.scalars(select(Document))).all() == []
        assert (await session.scalars(select(Page))).all() == []


async def test_a_second_request_adds_no_second_entry(ingestion):
    workspace_id = await new_workspace(ingestion.database)
    document_id, _ = await queue_file(
        ingestion.database, ingestion.files, workspace_id, ENGLISH_PAGE.encode(), "txt"
    )
    await delete_document(ingestion, workspace_id, document_id)
    await delete_document(ingestion, workspace_id, document_id)
    async with ingestion.database.session(Scope(workspace_id)) as session:
        assert len((await session.scalars(select(DeletionLedger))).all()) == 2
