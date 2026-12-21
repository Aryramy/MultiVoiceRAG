"""Turns queued uploads into searchable versions, one batch of pages at a time.

Each batch: parse in the sandbox, judge the raw text, cut passages, embed, remove this page
range's points left by this or earlier attempts, write the new points, then save pages, chunks
and progress together inside `fenced`. A crash at any step repeats only that batch, so nothing
is lost or doubled. A version becomes searchable only after its last page, in the same
transaction that retires the version it replaces.

Pages whose text is unusable are kept but get no passages. If any remain at the end, the job
pauses and the version waits for OCR (Phase 3C); it is never searchable meanwhile.

Run alone with `python -m app.ingestion.worker`. Locally the API runs it in its own process
instead, because embedded Qdrant allows one process.
"""

import asyncio
import contextlib
import hashlib
import json
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.embeddings import Embedder, build_embedder, current_space
from app.adapters.files import FileStore, build_files
from app.adapters.vector_store import Point, VectorStore, build_vector_store, vector_id
from app.core.config import Settings
from app.db.models import (
    Chunk,
    Document,
    DocumentVersion,
    EmbeddingSpace,
    JobState,
    Page,
    VersionState,
    Workspace,
)
from app.db.session import Database, Scope
from app.ingestion import sandbox
from app.ingestion.chunking import passages
from app.ingestion.leases import Lease, LeaseLost, claim, fenced
from app.ingestion.normalize import normalize
from app.ingestion.quality import ARABIC, NEEDS_OCR, Quality, assess

log = logging.getLogger(__name__)

LANGUAGE_BATCH = 50


class ParseFailed(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Worker:
    def __init__(
        self,
        settings: Settings,
        database: Database,
        files: FileStore,
        vectors: VectorStore,
        embedder: Embedder,
        check_slot: asyncio.Semaphore | None = None,
    ) -> None:
        self.settings = settings
        self.database = database
        self.files = files
        self.vectors = vectors
        self.embedder = embedder
        # Shared with uploads, so only one untrusted file is open at a time.
        self.check_slot = check_slot or asyncio.Semaphore(1)

    # Loop

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                busy = await self.run_once()
            except Exception as error:
                # Only the type: messages can quote document text.
                log.error("Ingestion round failed: %s", type(error).__name__)
                busy = False
            if not busy:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), self.settings.ingestion_poll_seconds)

    async def run_once(self) -> bool:
        """One job from each workspace that has one waiting. One workspace at a time, so
        row-level security stays on."""
        async with self.database.session(Scope(operator=True)) as session:
            workspaces = (await session.scalars(select(Workspace.id))).all()
        busy = False
        for workspace_id in workspaces:
            busy = await self.run_workspace(workspace_id) or busy
        return busy

    async def run_workspace(self, workspace_id: uuid.UUID, max_batches: int | None = None) -> bool:
        """Claim and work on one job. False if none was waiting. `max_batches` stops early and
        leaves the job running, as a crash would; for tests."""
        async with self.database.session(Scope(workspace_id)) as session:
            lease = await claim(session, self.settings.ingestion_lease_seconds)
            if lease is None:
                return False
            log.info("Job claimed: %s attempt %d", lease.job_id, lease.attempt)
            try:
                await self._work(session, workspace_id, lease, max_batches)
            except LeaseLost:
                log.warning("Lease lost: %s attempt %d", lease.job_id, lease.attempt)
            return True

    # One job

    async def _work(
        self,
        session: AsyncSession,
        workspace_id: uuid.UUID,
        lease: Lease,
        max_batches: int | None,
    ) -> None:
        row = (
            await session.execute(
                select(DocumentVersion, Document)
                .join(Document, Document.id == DocumentVersion.document_id)
                .where(DocumentVersion.id == lease.version_id)
            )
        ).one()
        await session.commit()
        version, document = row
        if lease.attempt > self.settings.ingestion_max_attempts:
            # Claims count crashes too, so a file that keeps killing the worker stops here.
            await self._fail(session, lease, "too_many_attempts")
            return
        if document.deleted_at is not None or version.storage_key is None:
            await self._fail(session, lease, "file_missing")
            return
        path = self.files.local_path(version.storage_key)
        if not path.is_file():
            await self._fail(session, lease, "file_missing")
            return

        space = await current_space(session, self.embedder)
        await self.vectors.prepare(space)
        try:
            total, _ = await self._parse(path, version.kind, 0, 0)
        except ParseFailed as error:
            await self._fail(session, lease, error.code)
            return
        seconds = self.settings.ingestion_lease_seconds
        async with fenced(session, lease, seconds, total_pages=total):
            await session.execute(
                update(DocumentVersion)
                .where(DocumentVersion.id == version.id)
                .values(state=VersionState.PROCESSING.value, page_count=total)
                .execution_options(synchronize_session=False)
            )

        first, batches = lease.next_page, 0
        while first <= total:
            if max_batches is not None and batches >= max_batches:
                return
            last = min(first + self.settings.ingestion_batch_pages - 1, total)
            try:
                _, items = await self._parse(path, version.kind, first, last)
            except ParseFailed as error:
                await self._fail(session, lease, error.code)
                return
            await self._save_batch(
                session, workspace_id, lease, space, version, document, first, last, items
            )
            first, batches = last + 1, batches + 1
        await self._finish(session, lease, version, space)

    async def _save_batch(
        self,
        session: AsyncSession,
        workspace_id: uuid.UUID,
        lease: Lease,
        space: EmbeddingSpace,
        version: DocumentVersion,
        document: Document,
        first: int,
        last: int,
        items: list[dict],
    ) -> None:
        pages, chunks = [], []
        for item in items:
            number, text = int(item["number"]), str(item["text"])
            quality = assess(text, bool(item["images"]))
            pages.append(
                Page(
                    version_id=version.id,
                    page_number=number,
                    source="text" if quality is Quality.GOOD else "skipped",
                    text=text,
                    quality=quality.value,
                    content_hash=hashlib.sha256(text.encode()).hexdigest(),
                )
            )
            if quality is not Quality.GOOD:
                continue
            for passage in passages(text):
                chunks.append(
                    Chunk(
                        version_id=version.id,
                        page_start=number,
                        page_end=number,
                        ordinal=passage.ordinal,
                        text=passage.text,
                        normalised_text=normalize(passage.text),
                        vector_id=vector_id(version.id, number, passage.ordinal, lease.attempt),
                    )
                )
        vectors = await self.embedder.embed([c.text for c in chunks]) if chunks else []
        points = [
            Point(
                vector_id=c.vector_id,
                vector=v,
                document_id=document.id,
                version_id=version.id,
                visibility=document.visibility,
                page_start=c.page_start,
                page_end=c.page_end,
                attempt=lease.attempt,
            )
            for c, v in zip(chunks, vectors, strict=True)
        ]
        await self.vectors.remove_pages(workspace_id, space, version.id, first, last, lease.attempt)
        await self.vectors.write(workspace_id, space, points)
        seconds = self.settings.ingestion_lease_seconds
        async with fenced(session, lease, seconds, next_page=last + 1):
            # Normally empty: a batch that committed is never done again. Kept so a repeat
            # can never fail on, or double, rows that are already there.
            in_range = (Chunk.version_id == version.id, Chunk.page_start.between(first, last))
            await session.execute(
                delete(Chunk).where(*in_range).execution_options(synchronize_session=False)
            )
            await session.execute(
                delete(Page)
                .where(Page.version_id == version.id, Page.page_number.between(first, last))
                .execution_options(synchronize_session=False)
            )
            session.add_all([*pages, *chunks])
        # Saved rows are not needed again; a long file must not pile up in memory.
        session.expunge_all()
        log.info("Pages saved: %s %d-%d, %d passages", version.id, first, last, len(chunks))

    async def _finish(
        self,
        session: AsyncSession,
        lease: Lease,
        version: DocumentVersion,
        space: EmbeddingSpace,
    ) -> None:
        language = await self._language(session, version.id)
        waiting = await session.scalar(
            select(func.count())
            .select_from(Page)
            .where(Page.version_id == version.id, Page.quality.in_([q.value for q in NEEDS_OCR]))
        )
        await session.commit()
        seconds = self.settings.ingestion_lease_seconds
        if waiting:
            async with fenced(
                session, lease, seconds, state=JobState.PAUSED.value, error_code="ocr_needed"
            ):
                await self._set_version(
                    session,
                    version.id,
                    state=VersionState.AWAITING_OCR.value,
                    error_code="ocr_needed",
                    language=language,
                )
            log.info("Waiting for OCR: %s, %d pages", version.id, waiting)
            return
        async with fenced(session, lease, seconds, state=JobState.DONE.value, error_code=None):
            # The old version first: only one per document may be searchable.
            await session.execute(
                update(DocumentVersion)
                .where(
                    DocumentVersion.document_id == version.document_id,
                    DocumentVersion.state == VersionState.SEARCHABLE.value,
                    DocumentVersion.id != version.id,
                )
                .values(state=VersionState.SUPERSEDED.value)
                .execution_options(synchronize_session=False)
            )
            await self._set_version(
                session,
                version.id,
                state=VersionState.SEARCHABLE.value,
                embedding_space_id=space.id,
                published_at=datetime.now(UTC),
                language=language,
                error_code=None,
            )
        log.info("Searchable: %s", version.id)

    async def _fail(self, session: AsyncSession, lease: Lease, code: str) -> None:
        seconds = self.settings.ingestion_lease_seconds
        async with fenced(session, lease, seconds, state=JobState.FAILED.value, error_code=code):
            await self._set_version(
                session, lease.version_id, state=VersionState.FAILED.value, error_code=code
            )
        log.warning("Job failed: %s %s", lease.job_id, code)

    @staticmethod
    async def _set_version(session: AsyncSession, version_id: uuid.UUID, **values) -> None:
        await session.execute(
            update(DocumentVersion)
            .where(DocumentVersion.id == version_id)
            .values(**values)
            .execution_options(synchronize_session=False)
        )

    @staticmethod
    async def _language(session: AsyncSession, version_id: uuid.UUID) -> str | None:
        """ar, en or mixed, from the usable pages. Reads a few pages at a time."""
        arabic = latin = 0
        after = 0
        while True:
            rows = (
                await session.execute(
                    select(Page.page_number, Page.text)
                    .where(
                        Page.version_id == version_id,
                        Page.source == "text",
                        Page.page_number > after,
                    )
                    .order_by(Page.page_number)
                    .limit(LANGUAGE_BATCH)
                )
            ).all()
            await session.commit()
            for number, text in rows:
                arabic += len(ARABIC.findall(text))
                latin += sum(1 for c in text if c.isascii() and c.isalpha())
                after = number
            if len(rows) < LANGUAGE_BATCH:
                break
        if arabic + latin == 0:
            return None
        share = arabic / (arabic + latin)
        return "ar" if share >= 0.8 else "en" if share <= 0.2 else "mixed"

    async def _parse(self, path: Path, kind: str, first: int, last: int) -> tuple[int, list]:
        seconds, memory_mb = self.settings.file_check_seconds, self.settings.file_check_memory_mb
        arguments = [
            "-m",
            "app.ingestion.parse_file",
            str(path),
            kind,
            str(memory_mb),
            str(seconds),
            str(first),
            str(last),
        ]
        try:
            async with self.check_slot:
                result = json.loads(await sandbox.run(arguments, seconds, memory_mb))
        except (sandbox.SandboxFailure, ValueError) as error:
            log.warning("Parsing stopped: %s", getattr(error, "reason", "no_answer"))
            raise ParseFailed("file_too_complex") from None
        if "error" in result:
            raise ParseFailed(result["error"])
        return int(result["pages"]), result["items"]


def build_worker(
    settings: Settings,
    database: Database,
    files: FileStore,
    vectors: VectorStore,
    check_slot: asyncio.Semaphore | None = None,
) -> Worker:
    return Worker(settings, database, files, vectors, build_embedder(settings), check_slot)


async def _main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = Settings()
    database = Database(settings.database_url)
    vectors = build_vector_store(settings)
    worker = build_worker(settings, database, build_files(settings), vectors)
    try:
        await worker.run(asyncio.Event())
    finally:
        await vectors.close()
        await database.close()


if __name__ == "__main__":
    asyncio.run(_main())
