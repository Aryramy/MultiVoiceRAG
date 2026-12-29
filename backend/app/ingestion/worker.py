"""Turns queued uploads into searchable versions, one batch of pages at a time.

Each batch: parse in the sandbox, judge the raw text, cut passages, embed, remove this page
range's points left by this or earlier attempts, write the new points, then save pages, chunks
and progress together inside `fenced`. A crash at any step repeats only that batch, so nothing
is lost or doubled. A version becomes searchable only after its last page, in the same
transaction that retires the version it replaces.

Pages whose text is unusable are kept but get no passages. If any remain at the end, the job
pauses and the version waits for OCR; it is never searchable meanwhile.

After an admin approves OCR (app.ingestion.ocr_plan), the next claim does not read the file
again. It takes the waiting pages one at a time: from this workspace's cache, or drawn in the
sandbox and read by the OCR adapter, through the provider gate on every page. Each page is
saved with its passages, vectors and use of the allowance in one `fenced` save, so a crash
repeats only that page. Whatever is left of the allowance goes back when the job ends.

Each round also carries out due deletions (app.ingestion.deletion) and removes conversations
past their retention period (app.rag.retention).

Run alone with `python -m app.ingestion.worker`. Locally the API runs it in its own process
instead, because embedded Qdrant allows one process.
"""

import asyncio
import contextlib
import hashlib
import json
import logging
import uuid
from datetime import UTC, date, datetime
from pathlib import Path

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.embeddings import Embedder, build_embedder, current_space
from app.adapters.files import FileStore, build_files
from app.adapters.ocr import PROMPT_VERSION, OcrReaders, PageText, build_ocr
from app.adapters.vector_store import Point, VectorStore, build_vector_store, vector_id
from app.core import limits
from app.core.config import Settings
from app.core.crypto import SecretBox, build_box
from app.core.safe_http import SafeClient
from app.db.models import (
    Chunk,
    DeletionLedger,
    Document,
    DocumentVersion,
    EmbeddingSpace,
    FileKind,
    IngestionJob,
    JobState,
    OcrCache,
    OcrResult,
    OcrSettings,
    Page,
    VersionState,
    Workspace,
)
from app.db.session import Database, Scope
from app.ingestion import sandbox
from app.ingestion.chunking import passages
from app.ingestion.deletion import Deleter
from app.ingestion.index import build_points
from app.ingestion.leases import Lease, LeaseLost, claim, fenced, renew
from app.ingestion.normalize import normalize
from app.ingestion.ocr_plan import OcrBlocked, check_ocr_allowed, release, use_page, waiting
from app.ingestion.parsing import ParseFailed, parse, read_tables
from app.ingestion.quality import ARABIC, Quality, assess
from app.ingestion.tabular import KINDS as TABULAR
from app.providers import ProviderError
from app.rag import retention

log = logging.getLogger(__name__)

LANGUAGE_BATCH = 50
# Worth another try of the same page. Anything else pauses the job at once.
PASSING = {"provider_rate_limited", "provider_unreachable", "provider_error", "ocr_bad_output"}
PNG = b"\x89PNG\r\n\x1a\n"


class PauseOcr(Exception):
    """OCR cannot go on now. The job pauses for the admin with this code."""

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
        ocr: OcrReaders,
        check_slot: asyncio.Semaphore | None = None,
    ) -> None:
        self.settings = settings
        self.database = database
        self.files = files
        self.vectors = vectors
        self.embedder = embedder
        self.ocr = ocr
        self.deleter = Deleter(database, files, vectors)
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
            busy = bool(await self.deleter.run_workspace(workspace_id)) or busy
            await retention.sweep(self.database, workspace_id)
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
                select(DocumentVersion, Document, IngestionJob)
                .join(Document, Document.id == DocumentVersion.document_id)
                .join(IngestionJob, IngestionJob.version_id == DocumentVersion.id)
                .where(DocumentVersion.id == lease.version_id)
            )
        ).one()
        await session.commit()
        version, document, job = row
        ocr_pass = job.ocr_approved_at is not None
        # Claims count crashes too, so a file that keeps killing the worker stops here. The
        # OCR pass after an approval has its own count.
        claims = lease.attempt - (job.attempts_at_approval if ocr_pass else 0)
        if claims > self.settings.ingestion_max_attempts:
            await self._fail(session, lease, "too_many_attempts")
            return
        if document.deleted_at is not None:
            await self._fail(session, lease, "deleted")
            return
        if version.storage_key is None:
            await self._fail(session, lease, "file_missing")
            return
        path = self.files.local_path(version.storage_key)
        if not path.is_file():
            await self._fail(session, lease, "file_missing")
            return

        space = await current_space(session, self.embedder)
        await self.vectors.prepare(space, workspace_id)
        if ocr_pass:
            await self._ocr_pass(session, workspace_id, lease, space, version, document, path)
            return
        # A spreadsheet is read once and whole: its tables cannot be made page by page. A repeat
        # writes the same tables and the same pages.
        whole: list[dict] | None = None
        known: dict = {}
        try:
            if version.kind in TABULAR:
                target = self.files.tables_path(version.storage_key)
                total, whole, known["tables"] = await read_tables(
                    self.settings, self.check_slot, path, version.kind, target
                )
            else:
                total, _ = await self._parse(path, version.kind, 0, 0)
        except ParseFailed as error:
            await self._fail(session, lease, error.code)
            return
        seconds = self.settings.ingestion_lease_seconds
        try:
            async with fenced(session, lease, seconds, total_pages=total):
                # Checked once, when the pages are first known: a limit lowered later must not
                # stop a file already taken in.
                if version.page_count is None:
                    await limits.take_turn(session)
                    if total > await limits.page_room(session, document.id):
                        raise ParseFailed("page_limit_reached")
                await self._set_version(
                    session,
                    version.id,
                    state=VersionState.PROCESSING.value,
                    page_count=total,
                    **known,
                )
        except ParseFailed as error:
            await self._fail(session, lease, error.code)
            return

        first, batches = lease.next_page, 0
        while first <= total:
            if max_batches is not None and batches >= max_batches:
                return
            if await self._deleted(session, document.id):
                await self._fail(session, lease, "deleted")
                return
            last = min(first + self.settings.ingestion_batch_pages - 1, total)
            try:
                if whole is not None:
                    items = whole[first - 1 : last]
                else:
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
            if "layout_error" in item:
                # Never the text of the page: it belongs to the workspace.
                log.warning(
                    "Page %s of version %s was read without its tables: %s",
                    number,
                    version.id,
                    item["layout_error"],
                )
            # A contents page can be left with no text at all. It is still not a scan.
            quality = assess(f"{text}\n{item.get('left_out', '')}", bool(item["images"]))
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
            if quality is Quality.GOOD:
                chunks += _chunks(version.id, number, text, lease.attempt)
        points = await self._points(chunks, document, version, lease.attempt)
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
        left = await session.scalar(
            select(func.count()).select_from(Page).where(Page.version_id == version.id, *waiting())
        )
        await session.commit()
        seconds = self.settings.ingestion_lease_seconds
        if left:
            async with fenced(
                session,
                lease,
                seconds,
                state=JobState.PAUSED.value,
                error_code="ocr_needed",
                ocr_approved_at=None,
            ):
                await release(session, lease.job_id)
                await self._set_version(
                    session,
                    version.id,
                    state=VersionState.AWAITING_OCR.value,
                    error_code="ocr_needed",
                    language=language,
                )
            log.info("Waiting for OCR: %s, %d pages", version.id, left)
            return
        async with fenced(session, lease, seconds, state=JobState.DONE.value, error_code=None):
            await release(session, lease.job_id)
            # The replaced version goes to the deletion ledger: its file, text and vectors
            # are removed now that this one takes its place.
            for old in await session.scalars(
                select(DocumentVersion).where(
                    DocumentVersion.document_id == version.document_id,
                    DocumentVersion.state == VersionState.SEARCHABLE.value,
                    DocumentVersion.id != version.id,
                )
            ):
                session.add(
                    DeletionLedger(
                        target_type="version",
                        target_id=old.id,
                        storage_key=old.storage_key,
                        file_sha256=old.file_sha256,
                    )
                )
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
            await release(session, lease.job_id)
            await self._set_version(
                session, lease.version_id, state=VersionState.FAILED.value, error_code=code
            )
        log.warning("Job failed: %s %s", lease.job_id, code)

    # OCR

    async def _ocr_pass(
        self,
        session: AsyncSession,
        workspace_id: uuid.UUID,
        lease: Lease,
        space: EmbeddingSpace,
        version: DocumentVersion,
        document: Document,
        path: Path,
    ) -> None:
        seconds = self.settings.ingestion_lease_seconds
        async with fenced(session, lease, seconds):
            await self._set_version(session, version.id, state=VersionState.PROCESSING.value)
        try:
            while True:
                if await self._deleted(session, document.id):
                    await self._fail(session, lease, "deleted")
                    return
                job = await session.scalar(
                    select(IngestionJob).where(IngestionJob.id == lease.job_id)
                )
                number = await session.scalar(
                    select(Page.page_number)
                    .where(Page.version_id == version.id, *waiting())
                    .order_by(Page.page_number)
                    .limit(1)
                )
                if number is None:
                    await session.commit()
                    break
                if version.kind != FileKind.PDF.value:
                    raise PauseOcr("ocr_not_possible")
                try:
                    chosen = await check_ocr_allowed(session)
                except OcrBlocked as error:
                    raise PauseOcr(error.code) from None
                cached = await self._cached(session, version, number, chosen)
                await session.commit()
                if cached is not None:
                    found, billed = cached, False
                else:
                    if job.ocr_pages_reserved < 1:
                        # The cache lost a page after the estimate; it needs a new approval.
                        raise PauseOcr("ocr_allowance_used")
                    png = await self._render(path, number)
                    found, billed = await self._read(session, lease, chosen, png, number), True
                await self._save_ocr_page(
                    session,
                    workspace_id,
                    lease,
                    space,
                    version,
                    document,
                    number,
                    found,
                    chosen,
                    billed,
                    job.ocr_month,
                )
        except PauseOcr as pause:
            await self._pause_ocr(session, lease, version.id, pause.code)
            return
        except ParseFailed as error:
            await self._fail(session, lease, error.code)
            return
        await self._finish(session, lease, version, space)

    async def _cached(
        self, session: AsyncSession, version: DocumentVersion, number: int, chosen: OcrSettings
    ) -> PageText | None:
        if not version.file_sha256:
            return None
        result = await session.scalar(
            select(OcrCache.result).where(
                OcrCache.file_sha256 == version.file_sha256,
                OcrCache.page_number == number,
                OcrCache.ocr_provider == chosen.provider,
                OcrCache.ocr_model_version == chosen.model,
                OcrCache.prompt_version == PROMPT_VERSION,
            )
        )
        return PageText.from_cache(result) if result is not None else None

    async def _read(
        self, session: AsyncSession, lease: Lease, chosen: OcrSettings, png: bytes, number: int
    ) -> PageText:
        """One page from the OCR adapter, with a few more tries when the provider is busy."""
        seconds = self.settings.ingestion_lease_seconds
        tries = self.settings.ocr_retries + 1
        for attempt in range(tries):
            # A slow model can take minutes, longer than an unrenewed lease.
            await renew(session, lease, seconds)
            try:
                reader = await self.ocr.reader(session, chosen)
                await session.commit()
                return await reader.read_page(png, number)
            except ProviderError as error:
                await session.rollback()
                if error.code in PASSING and attempt < tries - 1:
                    log.info("OCR retry: %s page %d %s", lease.job_id, number, error.code)
                    await asyncio.sleep(self.settings.ocr_retry_seconds * 2**attempt)
                    continue
                if error.code == "ocr_bad_output":
                    # The provider answered, so the page counts, but there is nothing to keep.
                    return PageText("", OcrResult.UNREADABLE, chosen.model)
                raise PauseOcr(error.code) from None
        raise PauseOcr("provider_error")

    async def _save_ocr_page(
        self,
        session: AsyncSession,
        workspace_id: uuid.UUID,
        lease: Lease,
        space: EmbeddingSpace,
        version: DocumentVersion,
        document: Document,
        number: int,
        found: PageText,
        chosen: OcrSettings,
        billed: bool,
        month: date | None,
    ) -> None:
        text = found.text
        usable = (
            found.confidence is not OcrResult.UNREADABLE
            and bool(text.strip())
            and assess(text) is Quality.GOOD
        )
        result = found.confidence if usable else OcrResult.UNREADABLE
        chunks = _chunks(version.id, number, text, lease.attempt) if usable else []
        points = await self._points(chunks, document, version, lease.attempt)
        await self.vectors.remove_pages(
            workspace_id, space, version.id, number, number, lease.attempt
        )
        await self.vectors.write(workspace_id, space, points)
        changes: dict = {}
        if billed:
            changes["ocr_pages_reserved"] = IngestionJob.ocr_pages_reserved - 1
        seconds = self.settings.ingestion_lease_seconds
        async with fenced(session, lease, seconds, **changes):
            if billed:
                await use_page(session, month)
                await self._store_in_cache(session, version, number, chosen, found)
            await session.execute(
                delete(Chunk)
                .where(Chunk.version_id == version.id, Chunk.page_start == number)
                .execution_options(synchronize_session=False)
            )
            values: dict = {"ocr_result": result.value}
            if usable:
                values.update(
                    source="ocr", text=text, content_hash=hashlib.sha256(text.encode()).hexdigest()
                )
            await session.execute(
                update(Page)
                .where(Page.version_id == version.id, Page.page_number == number)
                .values(**values)
                .execution_options(synchronize_session=False)
            )
            session.add_all(chunks)
        session.expunge_all()
        log.info("OCR page saved: %s %d %s, %d passages", version.id, number, result, len(chunks))

    @staticmethod
    async def _store_in_cache(
        session: AsyncSession,
        version: DocumentVersion,
        number: int,
        chosen: OcrSettings,
        found: PageText,
    ) -> None:
        if not version.file_sha256:
            return
        known = await session.scalar(
            select(OcrCache.id).where(
                OcrCache.file_sha256 == version.file_sha256,
                OcrCache.page_number == number,
                OcrCache.ocr_provider == chosen.provider,
                OcrCache.ocr_model_version == chosen.model,
                OcrCache.prompt_version == PROMPT_VERSION,
            )
        )
        if known is None:
            session.add(
                OcrCache(
                    file_sha256=version.file_sha256,
                    page_number=number,
                    ocr_provider=chosen.provider,
                    ocr_model_version=chosen.model,
                    prompt_version=PROMPT_VERSION,
                    result=found.cached(),
                )
            )

    async def _pause_ocr(
        self, session: AsyncSession, lease: Lease, version_id: uuid.UUID, code: str
    ) -> None:
        """Back to the admin, with the reason. Unused pages go back to the month."""
        await session.rollback()
        seconds = self.settings.ingestion_lease_seconds
        async with fenced(
            session,
            lease,
            seconds,
            state=JobState.PAUSED.value,
            error_code=code,
            ocr_approved_at=None,
        ):
            await release(session, lease.job_id)
            await self._set_version(
                session, version_id, state=VersionState.AWAITING_OCR.value, error_code=code
            )
        log.info("OCR paused: %s %s", lease.job_id, code)

    async def _render(self, path: Path, number: int) -> bytes:
        seconds, memory_mb = self.settings.file_check_seconds, self.settings.file_check_memory_mb
        arguments = [
            "-m",
            "app.ingestion.render_page",
            str(path),
            str(memory_mb),
            str(seconds),
            str(number),
        ]
        try:
            async with self.check_slot:
                output = await sandbox.run(arguments, seconds, memory_mb)
        except sandbox.SandboxFailure as error:
            log.warning("Drawing stopped: %s", error.reason)
            raise ParseFailed("file_too_complex") from None
        if not output.startswith(PNG):
            try:
                code = str(json.loads(output)["error"])
            except (ValueError, KeyError, TypeError):
                code = "file_too_complex"
            raise ParseFailed(code)
        return output

    # Shared

    async def _points(
        self, chunks: list[Chunk], document: Document, version: DocumentVersion, attempt: int
    ) -> list[Point]:
        return await build_points(
            self.embedder,
            chunks,
            title=document.title,
            document_id=document.id,
            version_id=version.id,
            visibility=document.visibility,
            attempt=attempt,
        )

    @staticmethod
    async def _deleted(session: AsyncSession, document_id: uuid.UUID) -> bool:
        deleted_at = await session.scalar(
            select(Document.deleted_at).where(Document.id == document_id)
        )
        await session.commit()
        return deleted_at is not None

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
                        Page.source.in_(("text", "ocr")),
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
        return await parse(self.settings, self.check_slot, path, kind, first, last)


def _chunks(version_id: uuid.UUID, number: int, text: str, attempt: int) -> list[Chunk]:
    return [
        Chunk(
            version_id=version_id,
            page_start=number,
            page_end=number,
            ordinal=passage.ordinal,
            text=passage.text,
            normalised_text=normalize(passage.text),
            vector_id=vector_id(version_id, number, passage.ordinal, attempt),
        )
        for passage in passages(text)
    ]


def build_worker(
    settings: Settings,
    database: Database,
    files: FileStore,
    vectors: VectorStore,
    check_slot: asyncio.Semaphore | None = None,
    box: SecretBox | None = None,
    http: SafeClient | None = None,
    embedder: Embedder | None = None,
) -> Worker:
    """`embedder`: the API's own, so a real model is loaded into memory only once."""
    ocr = build_ocr(
        settings, box or build_box(settings), http or SafeClient(settings.allow_private_endpoints)
    )
    embedder = embedder or build_embedder(settings)
    return Worker(settings, database, files, vectors, embedder, ocr, check_slot)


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
