"""Deletion: search access ends at once, then the deletion ledger removes everything else.

A request (`request_document_deletion`, `request_version_deletion`) marks the document deleted,
which search already filters out, stops any job that is not running, returns its OCR
allowance and writes ledger entries. Superseded versions get an entry when their replacement
is published.

`Deleter` works through the entries in the worker loop. For a version: its vectors in every
embedding space, its passages and pages, its OCR cache unless another live version in the same
workspace has the same file, the file itself, and finally the version row. For a document:
its row, once all its versions are gone. Every step can be repeated, so a crash or a replay
after a restore is safe. Failures are retried a bounded number of times, then left as stuck.

The ledger records only our own error codes. The PostgreSQL app role may change only its
progress columns.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import case, delete, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.files import FileStore
from app.adapters.vector_store import VectorStore
from app.db.models import (
    Chunk,
    DeletionLedger,
    Document,
    DocumentVersion,
    EmbeddingSpace,
    IngestionJob,
    JobState,
    OcrCache,
    Page,
    VersionState,
)
from app.db.session import Database, Scope
from app.ingestion.ocr_plan import release

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 8
# Minutes before each retry. All eight fit well inside the 24-hour promise.
BACKOFF_MINUTES = (1, 2, 4, 8, 16, 32, 64, 128)
# How soon to look again while a worker still holds the version's job.
BUSY_SECONDS = 30
BATCH = 20
NOT_STARTED = (VersionState.AWAITING_UPLOAD.value, VersionState.RECEIVING.value)
STOPPABLE = (JobState.QUEUED.value, JobState.PAUSED.value)


class _Failed(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def ledgered(version_id_column) -> object:
    """True for versions that have a deletion entry: never shown or served again."""
    return exists(
        select(DeletionLedger.id).where(
            DeletionLedger.target_type == "version", DeletionLedger.target_id == version_id_column
        )
    )


# Requests. The caller adds its audit entry and commits.


async def request_version_deletion(
    session: AsyncSession, version: DocumentVersion, requested_by: uuid.UUID | None
) -> None:
    await _add_entry(session, "version", version.id, version, requested_by)
    if version.state in NOT_STARTED:
        # An upload still arriving then fails, and removes its own quarantined file.
        await session.execute(
            update(DocumentVersion)
            .where(DocumentVersion.id == version.id, DocumentVersion.state.in_(NOT_STARTED))
            .values(state=VersionState.EXPIRED.value)
            .execution_options(synchronize_session=False)
        )
    await stop_job(session, version.id)


async def request_document_deletion(
    session: AsyncSession, document: Document, requested_by: uuid.UUID | None
) -> None:
    document.deleted_at = datetime.now(UTC)
    versions = (
        await session.scalars(
            select(DocumentVersion).where(DocumentVersion.document_id == document.id)
        )
    ).all()
    for version in versions:
        await request_version_deletion(session, version, requested_by)
    await _add_entry(session, "document", document.id, None, requested_by)


async def stop_job(session: AsyncSession, version_id: uuid.UUID) -> None:
    """A job that is not running stops here. A running one notices the deletion itself."""
    job_id = await session.scalar(
        select(IngestionJob.id).where(IngestionJob.version_id == version_id)
    )
    if job_id is None:
        return
    stopped = await session.execute(
        update(IngestionJob)
        .where(IngestionJob.id == job_id, IngestionJob.state.in_(STOPPABLE))
        .values(state=JobState.FAILED.value, error_code="deleted")
        .execution_options(synchronize_session=False)
    )
    # Only after it stopped, so no worker is still spending the pages.
    if stopped.rowcount == 1:
        await release(session, job_id)


async def _add_entry(
    session: AsyncSession,
    target_type: str,
    target_id: uuid.UUID,
    version: DocumentVersion | None,
    requested_by: uuid.UUID | None,
) -> None:
    known = await session.scalar(
        select(DeletionLedger.id).where(
            DeletionLedger.target_type == target_type, DeletionLedger.target_id == target_id
        )
    )
    if known is None:
        session.add(
            DeletionLedger(
                target_type=target_type,
                target_id=target_id,
                storage_key=version.storage_key if version else None,
                file_sha256=version.file_sha256 if version else None,
                requested_by=requested_by,
            )
        )
        await session.flush()


# Carrying them out


class Deleter:
    def __init__(self, database: Database, files: FileStore, vectors: VectorStore) -> None:
        self.database, self.files, self.vectors = database, files, vectors

    async def run_workspace(self, workspace_id: uuid.UUID, replay: bool = False) -> int:
        """Entries that are due. `replay` repeats every entry, finished or stuck, as after a
        restore. Returns how many were handled."""
        async with self.database.session(Scope(workspace_id)) as session:
            query = select(DeletionLedger)
            if not replay:
                due = or_(
                    DeletionLedger.next_retry_at.is_(None),
                    DeletionLedger.next_retry_at <= datetime.now(UTC),
                )
                query = query.where(
                    DeletionLedger.completed_at.is_(None),
                    DeletionLedger.attempts < MAX_ATTEMPTS,
                    due,
                ).limit(BATCH)
            # Versions first, so their document can go in the same round.
            query = query.order_by(
                case((DeletionLedger.target_type == "version", 0), else_=1),
                DeletionLedger.requested_at,
                DeletionLedger.id,
            )
            entries = (await session.scalars(query)).all()
            await session.commit()
            for entry in entries:
                await self._handle(session, workspace_id, entry)
            return len(entries)

    async def _handle(
        self, session: AsyncSession, workspace_id: uuid.UUID, entry: DeletionLedger
    ) -> None:
        try:
            if entry.target_type == "version":
                done = await self._version(session, workspace_id, entry)
            else:
                done = await self._document(session, entry)
        except _Failed as failure:
            await session.rollback()
            await self._failed(session, entry, failure.code)
            return
        now = datetime.now(UTC)
        values = (
            {"completed_at": now, "last_error": None, "next_retry_at": None}
            if done
            else {"next_retry_at": now + timedelta(seconds=BUSY_SECONDS)}
        )
        await self._progress(session, entry.id, **values)
        if done:
            log.info("Deleted: %s %s", entry.target_type, entry.target_id)

    async def _version(
        self, session: AsyncSession, workspace_id: uuid.UUID, entry: DeletionLedger
    ) -> bool:
        version_id = entry.target_id
        try:
            job = await session.scalar(
                select(IngestionJob).where(IngestionJob.version_id == version_id)
            )
            if (
                job is not None
                and job.state == JobState.RUNNING.value
                and job.lease_expires_at is not None
                and job.lease_expires_at > datetime.now(UTC)
            ):
                # Its worker stops at its next save; anything it writes until then goes too.
                await session.commit()
                return False
            await stop_job(session, version_id)
            spaces = (await session.scalars(select(EmbeddingSpace))).all()
            await session.commit()
        except Exception:
            raise _Failed("database_failed") from None

        try:
            for space in spaces:
                await self.vectors.remove_version(workspace_id, space, version_id)
        except Exception:
            raise _Failed("vector_store_failed") from None

        try:
            for model in (Chunk, Page):
                await session.execute(
                    delete(model)
                    .where(model.version_id == version_id)
                    .execution_options(synchronize_session=False)
                )
            if entry.file_sha256 and not await self._file_still_used(session, entry):
                await session.execute(
                    delete(OcrCache)
                    .where(OcrCache.file_sha256 == entry.file_sha256)
                    .execution_options(synchronize_session=False)
                )
            await session.commit()
        except Exception:
            raise _Failed("database_failed") from None

        try:
            if entry.storage_key:
                await self.files.delete(entry.storage_key)
            await self.files.discard(version_id)
        except Exception:
            raise _Failed("file_store_failed") from None

        try:
            for statement in (
                delete(IngestionJob).where(IngestionJob.version_id == version_id),
                delete(DocumentVersion).where(DocumentVersion.id == version_id),
            ):
                await session.execute(statement.execution_options(synchronize_session=False))
            await session.commit()
        except Exception:
            raise _Failed("database_failed") from None
        return True

    @staticmethod
    async def _file_still_used(session: AsyncSession, entry: DeletionLedger) -> bool:
        """Another version in this workspace that is not being deleted has the same file."""
        others = await session.scalar(
            select(func.count())
            .select_from(DocumentVersion)
            .where(
                DocumentVersion.file_sha256 == entry.file_sha256,
                DocumentVersion.id != entry.target_id,
                ~ledgered(DocumentVersion.id),
            )
        )
        return bool(others)

    async def _document(self, session: AsyncSession, entry: DeletionLedger) -> bool:
        try:
            left = (
                await session.scalars(
                    select(DocumentVersion).where(DocumentVersion.document_id == entry.target_id)
                )
            ).all()
            if left:
                # A version added after the request: give it its own entry, then wait.
                for version in left:
                    await _add_entry(session, "version", version.id, version, entry.requested_by)
                    await stop_job(session, version.id)
                await session.commit()
                return False
            await session.execute(
                delete(Document)
                .where(Document.id == entry.target_id)
                .execution_options(synchronize_session=False)
            )
            await session.commit()
            return True
        except Exception:
            await session.rollback()
            raise _Failed("database_failed") from None

    async def _failed(self, session: AsyncSession, entry: DeletionLedger, code: str) -> None:
        attempts = entry.attempts + 1
        wait = BACKOFF_MINUTES[min(attempts, len(BACKOFF_MINUTES)) - 1]
        await self._progress(
            session,
            entry.id,
            attempts=attempts,
            last_error=code,
            next_retry_at=datetime.now(UTC) + timedelta(minutes=wait),
        )
        entry.attempts = attempts
        if attempts >= MAX_ATTEMPTS:
            log.error("Deletion stuck: %s %s %s", entry.target_type, entry.target_id, code)
        else:
            log.warning("Deletion failed: %s %s %s", entry.target_type, entry.target_id, code)

    @staticmethod
    async def _progress(session: AsyncSession, entry_id: uuid.UUID, **values: object) -> None:
        """Only the progress columns: the target can never change."""
        await session.execute(
            update(DeletionLedger)
            .where(DeletionLedger.id == entry_id)
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
