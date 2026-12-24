"""Reads the stored files of saved documents again, after a change to how files are read, such as
tables row by row. Only the text of pages is replaced here. `reindex` then cuts those pages again,
so a stop in between is mended by the next run.

Left as they are: pages read by OCR, skipped pages, and Word files whose text now fills another
number of pages, because their page numbers would no longer fit. Those must be uploaded again.
"""

import asyncio
import hashlib
import logging
import uuid
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.files import FileStore
from app.core.config import Settings
from app.db.models import Document, DocumentVersion, Page, Workspace
from app.db.session import Database, Scope
from app.ingestion.deletion import ledgered
from app.ingestion.parsing import ParseFailed, parse
from app.ingestion.quality import Quality, assess
from app.ingestion.reindex import WITH_PASSAGES

log = logging.getLogger(__name__)

# Text files are read as before.
KINDS = ("pdf", "docx")


@dataclass
class Reread:
    versions: int = 0
    pages: int = 0
    # Files that could not be read again, or whose pages no longer fit.
    left: int = 0


async def reread(
    database: Database,
    files: FileStore,
    settings: Settings,
    workspace_id: uuid.UUID | None = None,
) -> Reread:
    """Every workspace by default (the operator's command), or only the one given."""
    result = Reread()
    found = [workspace_id]
    if workspace_id is None:
        async with database.session(Scope(operator=True)) as session:
            found = list(await session.scalars(select(Workspace.id)))
    slot = asyncio.Semaphore(1)
    for one in found:
        async with database.session(Scope(one)) as session:
            versions = list(
                await session.scalars(
                    select(DocumentVersion)
                    .join(Document, Document.id == DocumentVersion.document_id)
                    .where(
                        DocumentVersion.state.in_(WITH_PASSAGES),
                        DocumentVersion.kind.in_(KINDS),
                        DocumentVersion.storage_key.is_not(None),
                        Document.deleted_at.is_(None),
                        ~ledgered(DocumentVersion.id),
                    )
                )
            )
            await session.commit()
            for version in versions:
                changed = await _version(session, files, settings, slot, version)
                if changed is None:
                    result.left += 1
                    log.warning("Not read again: %s", version.id)
                elif changed:
                    result.versions += 1
                    result.pages += changed
                    log.info("Read again: %s, %d pages changed", version.id, changed)
    return result


async def _version(
    session: AsyncSession,
    files: FileStore,
    settings: Settings,
    slot: asyncio.Semaphore,
    version: DocumentVersion,
) -> int | None:
    """How many pages changed, or None if the version was left as it is."""
    path = files.local_path(version.storage_key)
    if not path.is_file():
        return None
    found: dict[int, str] = {}
    first, total = 1, version.page_count or 1
    # The whole file first: a Word file must not be half in its old pages and half in new ones.
    while first <= total:
        last = min(first + settings.ingestion_batch_pages - 1, total)
        try:
            pages, items = await parse(settings, slot, path, version.kind, first, last)
        except ParseFailed:
            return None
        if pages != version.page_count:
            return None
        for item in items:
            text = str(item["text"])
            quality = assess(f"{text}\n{item.get('left_out', '')}", bool(item["images"]))
            if quality is Quality.GOOD:
                found[int(item["number"])] = text
        first = last + 1
    saved = await session.execute(
        select(Page.page_number, Page.content_hash).where(
            Page.version_id == version.id, Page.source == "text"
        )
    )
    changed = 0
    for number, old in saved.tuples().all():
        text = found.get(number)
        content_hash = hashlib.sha256((text or "").encode()).hexdigest()
        if text is None or content_hash == old:
            continue
        await session.execute(
            update(Page)
            .where(Page.version_id == version.id, Page.page_number == number)
            .values(text=text, content_hash=content_hash)
            .execution_options(synchronize_session=False)
        )
        changed += 1
    await session.commit()
    return changed
