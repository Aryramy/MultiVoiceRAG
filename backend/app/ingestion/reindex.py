"""Moves saved passages into the current embedding space, without parsing or OCR again.

Needed after the collection layout changes (collection version 2: one collection per workspace,
with keyword vectors) or after the embedding model changes. Passages are read from the
database, embedded again and written under their own vector ids, so search still matches them
to their chunks. Then each version records the new space, and its points in older spaces are
removed. Every step can be repeated: a second run rewrites the same points.

Run with the API stopped (`python -m app.cli reindex`): embedded Qdrant allows one process, and
a job that is running meanwhile could write into the old space.
"""

import logging
import uuid
from dataclasses import dataclass

from sqlalchemy import select, update

from app.adapters.embeddings import Embedder, current_space
from app.adapters.vector_store import Point, VectorStore
from app.db.models import (
    Chunk,
    Document,
    DocumentVersion,
    EmbeddingSpace,
    IngestionJob,
    VersionState,
    Workspace,
)
from app.db.session import Database, Scope
from app.ingestion.deletion import ledgered
from app.ingestion.keywords import passage_terms

log = logging.getLogger(__name__)

BATCH = 64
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
            if version.embedding_space_id == space.id:
                continue
            after = None
            while True:
                query = select(Chunk).where(Chunk.version_id == version.id).order_by(Chunk.id)
                if after is not None:
                    query = query.where(Chunk.id > after)
                chunks = (await session.scalars(query.limit(BATCH))).all()
                await session.commit()
                if not chunks:
                    break
                found = await embedder.embed([c.text for c in chunks])
                await vectors.write(
                    workspace_id,
                    space,
                    [
                        Point(
                            vector_id=c.vector_id,
                            vector=vector,
                            document_id=document.id,
                            version_id=version.id,
                            visibility=document.visibility,
                            page_start=c.page_start,
                            page_end=c.page_end,
                            attempt=attempts or 1,
                            words=passage_terms(c.text),
                        )
                        for c, vector in zip(chunks, found, strict=True)
                    ],
                )
                moved.passages += len(chunks)
                after = chunks[-1].id
                session.expunge_all()
            if version.embedding_space_id is not None:
                await session.execute(
                    update(DocumentVersion)
                    .where(DocumentVersion.id == version.id)
                    .values(embedding_space_id=space.id)
                    .execution_options(synchronize_session=False)
                )
                await session.commit()
            for old in others:
                await vectors.remove_version(workspace_id, old, version.id)
            moved.versions += 1
            log.info("Reindexed: %s", version.id)
