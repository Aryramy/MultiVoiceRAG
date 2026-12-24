"""Brings saved documents up to date with the app, without parsing or OCR again: cuts saved pages
again when the way of cutting has changed, and moves passages into the current embedding space.

Needed after the collection layout changes (collection version 2: one collection per workspace,
with keyword vectors) or after the embedding model changes. Passages are read from the
database, embedded again and written under their own vector ids, so search still matches them
to their chunks. Then each version records the new space, and its points in older spaces are
removed. Every step can be repeated: a second run rewrites the same points.

Cutting again works on a few pages at a time and leaves pages alone whose passages would stay the
same. New points are written first, then the passages are replaced in one transaction, then the
old points are removed. After a crash the old or the new passages of a page are complete, and a
second run finishes the work. A passage that keeps its text keeps its id; an older answer that
cites any other opens the cited page instead (app.api.chat).

Run with the API stopped (`python -m app.cli reindex`): embedded Qdrant allows one process, and
a job that is running meanwhile could write into the old space.
"""

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.embeddings import Embedder, current_space
from app.adapters.vector_store import Point, VectorStore
from app.db.models import (
    Chunk,
    Document,
    DocumentVersion,
    EmbeddingSpace,
    IngestionJob,
    Page,
    VersionState,
    Workspace,
)
from app.db.session import Database, Scope
from app.ingestion.chunking import passages
from app.ingestion.deletion import ledgered
from app.ingestion.keywords import passage_terms
from app.ingestion.normalize import normalize

log = logging.getLogger(__name__)

BATCH = 64
PAGES = 10
# Versions with passages worth keeping. Others are deleted or never got that far.
WITH_PASSAGES = (
    VersionState.PROCESSING.value,
    VersionState.AWAITING_OCR.value,
    VersionState.SEARCHABLE.value,
    VersionState.SUPERSEDED.value,
)


@dataclass
class Moved:
    versions: int = 0
    passages: int = 0
    # Versions whose pages were cut again, and their passages before and after.
    recut: int = 0
    before: int = 0
    after: int = 0


async def reindex(
    database: Database,
    vectors: VectorStore,
    embedder: Embedder,
    workspace_id: uuid.UUID | None = None,
) -> Moved:
    """Every workspace by default (the operator's command), or only the one given."""
    moved = Moved()
    if workspace_id is not None:
        await _workspace(database, vectors, embedder, workspace_id, moved)
        return moved
    async with database.session(Scope(operator=True)) as session:
        workspaces = (await session.scalars(select(Workspace.id))).all()
    for workspace_id in workspaces:
        await _workspace(database, vectors, embedder, workspace_id, moved)
    return moved


async def _workspace(
    database: Database,
    vectors: VectorStore,
    embedder: Embedder,
    workspace_id: uuid.UUID,
    moved: Moved,
) -> None:
    async with database.session(Scope(workspace_id)) as session:
        space = await current_space(session, embedder)
        others = (
            await session.scalars(select(EmbeddingSpace).where(EmbeddingSpace.id != space.id))
        ).all()
        rows = (
            await session.execute(
                select(DocumentVersion, Document, IngestionJob.attempts)
                .join(Document, Document.id == DocumentVersion.document_id)
                .outerjoin(IngestionJob, IngestionJob.version_id == DocumentVersion.id)
                .where(
                    DocumentVersion.state.in_(WITH_PASSAGES),
                    Document.deleted_at.is_(None),
                    ~ledgered(DocumentVersion.id),
                )
            )
        ).all()
        await session.commit()
        for version, document, attempts in rows:
            target = _Target(workspace_id, space, document, version, attempts or 1)
            if version.embedding_space_id != space.id:
                await _move(session, vectors, embedder, target, others, moved)
            await _recut(session, vectors, embedder, target, moved)


@dataclass(frozen=True)
class _Target:
    workspace_id: uuid.UUID
    space: EmbeddingSpace
    document: Document
    version: DocumentVersion
    attempt: int

    async def write(self, vectors: VectorStore, embedder: Embedder, chunks: list[Chunk]) -> None:
        for n in range(0, len(chunks), BATCH):
            batch = chunks[n : n + BATCH]
            found = await embedder.embed([c.text for c in batch])
            await vectors.write(
                self.workspace_id,
                self.space,
                [
                    Point(
                        vector_id=c.vector_id,
                        vector=vector,
                        document_id=self.document.id,
                        version_id=self.version.id,
                        visibility=self.document.visibility,
                        page_start=c.page_start,
                        page_end=c.page_end,
                        attempt=self.attempt,
                        words=passage_terms(c.text),
                    )
                    for c, vector in zip(batch, found, strict=True)
                ],
            )


async def _move(
    session: AsyncSession,
    vectors: VectorStore,
    embedder: Embedder,
    target: _Target,
    others: Sequence[EmbeddingSpace],
    moved: Moved,
) -> None:
    version, after = target.version, None
    while True:
        query = select(Chunk).where(Chunk.version_id == version.id).order_by(Chunk.id)
        if after is not None:
            query = query.where(Chunk.id > after)
        chunks = list(await session.scalars(query.limit(BATCH)))
        await session.commit()
        if not chunks:
            break
        await target.write(vectors, embedder, chunks)
        moved.passages += len(chunks)
        after = chunks[-1].id
        session.expunge_all()
    if version.embedding_space_id is not None:
        await session.execute(
            update(DocumentVersion)
            .where(DocumentVersion.id == version.id)
            .values(embedding_space_id=target.space.id)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
    for old in others:
        await vectors.remove_version(target.workspace_id, old, version.id)
    moved.versions += 1
    log.info("Reindexed: %s", version.id)


async def _recut(
    session: AsyncSession,
    vectors: VectorStore,
    embedder: Embedder,
    target: _Target,
    moved: Moved,
) -> None:
    version_id = target.version.id
    # Pages that have passages. Skipped and unreadable pages have none, and stay so.
    numbers = list(
        await session.scalars(
            select(Chunk.page_start)
            .where(Chunk.version_id == version_id)
            .distinct()
            .order_by(Chunk.page_start)
        )
    )
    await session.commit()
    before = after = 0
    recut = False
    for n in range(0, len(numbers), PAGES):
        batch = numbers[n : n + PAGES]
        texts = dict(
            (
                await session.execute(
                    select(Page.page_number, Page.text).where(
                        Page.version_id == version_id, Page.page_number.in_(batch)
                    )
                )
            )
            .tuples()
            .all()
        )
        saved: dict[int, list[Chunk]] = {}
        for chunk in await session.scalars(
            select(Chunk)
            .where(Chunk.version_id == version_id, Chunk.page_start.in_(batch))
            .order_by(Chunk.page_start, Chunk.ordinal)
        ):
            saved.setdefault(chunk.page_start, []).append(chunk)
        await session.commit()
        changed, chunks = [], []
        for number, old in saved.items():
            if number not in texts:
                continue
            # None at all for a page of contents lines only, once they are left out.
            wanted = [p.text for p in passages(texts[number])]
            if wanted == [c.text for c in old]:
                continue
            ids = {c.text: c.id for c in old}
            changed.append(number)
            before += len(old)
            chunks += [
                Chunk(
                    id=ids.pop(text, None) or uuid.uuid4(),
                    version_id=version_id,
                    page_start=number,
                    page_end=number,
                    ordinal=ordinal,
                    text=text,
                    normalised_text=normalize(text),
                    # New ids, so the points in use stay as they are until the passages change.
                    vector_id=uuid.uuid4(),
                )
                for ordinal, text in enumerate(wanted)
            ]
        session.expunge_all()
        if not changed:
            continue
        recut = True
        await target.write(vectors, embedder, chunks)
        after += len(chunks)
        await session.execute(
            delete(Chunk)
            .where(Chunk.version_id == version_id, Chunk.page_start.in_(changed))
            .execution_options(synchronize_session=False)
        )
        session.add_all(chunks)
        await session.commit()
        session.expunge_all()
    if numbers:
        in_use = select(Chunk.vector_id).where(Chunk.version_id == version_id)
        keep = list(await session.scalars(in_use))
        await session.commit()
        await vectors.remove_others(target.workspace_id, target.space, version_id, keep)
    if not recut:
        return
    moved.recut += 1
    moved.before += before
    moved.after += after
    log.info("Cut again: %s, %d passages became %d", version_id, before, after)
