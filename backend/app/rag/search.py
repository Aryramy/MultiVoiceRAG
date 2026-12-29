"""Hybrid search for one question: dense similarity and keyword terms, merged. And whole documents,
for a question that no single passage answers (app.rag.router).

The vector-store module does the filtering by workspace, role, visibility and saved chunks. What is
listed or read here goes by the same conditions (`openable`).
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.embeddings import Embedder, current_space
from app.adapters.vector_store import Hit, VectorStore, openable
from app.db.models import Chunk, Document, DocumentVersion, EmbeddingSpace, Page, Role
from app.ingestion.keywords import query_terms, words
from app.rag import table_sql
from app.rag.evidence import QUESTION_WORDS, SEARCH_LIMIT
from app.rag.injection import speaks_to_the_assistant
from app.rag.language import detect, other
from app.rag.router import Listed


async def find(
    session: AsyncSession,
    vectors: VectorStore,
    embedder: Embedder,
    *,
    workspace_id: uuid.UUID,
    role: Role,
    question: str,
    limit: int = SEARCH_LIMIT,
    translated: bool = False,
    documents: Sequence[uuid.UUID] = (),
) -> list[Hit]:
    """The best `limit` passages, then the nearest ones in the other language that are not among
    them (app.rag.evidence keeps places for those). A question that was translated to search the
    documents in its new language finds only those. `documents`: search only these."""
    space = await current_space(session, embedder)
    vector = (await embedder.embed_queries([question]))[0]
    # "How long does ... take" says nothing about the subject, but matches every introduction.
    asked = " ".join(w for w in words(question) if w not in QUESTION_WORDS)
    language = detect(question)
    return await vectors.search(
        session,
        workspace_id=workspace_id,
        role=role,
        space=space,
        vector=vector,
        words=query_terms(asked),
        limit=limit,
        also_language="" if translated else other(language),
        only_language=language if translated else "",
        documents=documents,
    )


async def listing(session: AsyncSession, space: EmbeddingSpace, role: Role) -> list[Listed]:
    """The documents this role may open, newest first."""
    rows = await session.execute(
        select(
            Document.id,
            Document.title,
            DocumentVersion.kind,
            DocumentVersion.page_count,
            DocumentVersion.tables,
        )
        .join(DocumentVersion, DocumentVersion.document_id == Document.id)
        .where(*openable(space, role))
        .order_by(Document.created_at.desc(), Document.id)
    )
    return [Listed(*row, tuple(table_sql.usable(sheets))) for *row, sheets in rows]


@dataclass(frozen=True)
class Spreadsheet:
    document_id: uuid.UUID
    version_id: uuid.UUID
    storage_key: str
    sheets: list[dict]


async def spreadsheet(
    session: AsyncSession, space: EmbeddingSpace, role: Role, documents: Sequence[uuid.UUID]
) -> Spreadsheet | None:
    """The one spreadsheet among these documents, or among all, that this role may open now. None
    when there is none or a choice: a query reads one document."""
    query = (
        select(Document.id, DocumentVersion.id, DocumentVersion.storage_key, DocumentVersion.tables)
        .join(DocumentVersion, DocumentVersion.document_id == Document.id)
        .where(*openable(space, role), DocumentVersion.storage_key.is_not(None))
    )
    if documents:
        query = query.where(Document.id.in_(documents))
    found = [
        Spreadsheet(*row, sheets)
        for *row, tables in await session.execute(query)
        if (sheets := table_sql.usable(tables))
    ]
    return found[0] if len(found) == 1 and len(documents) <= 1 else None


@dataclass(frozen=True)
class Whole:
    """All passages of some documents, in reading order, each with its document."""

    passages: list[tuple[uuid.UUID, Chunk]]
    # False when something is missing: a page that could not be read, a row of a long spreadsheet
    # that is not in its text, or a passage that was left out because it speaks to the assistant.
    # Then nobody may say what the documents do not hold.
    complete: bool


async def read_whole(
    session: AsyncSession,
    space: EmbeddingSpace,
    role: Role,
    documents: Sequence[uuid.UUID],
    most_chars: int,
) -> Whole | None:
    """These documents, or all this role may open, or None when they are too long."""
    query = (
        select(DocumentVersion.id, Document.id, DocumentVersion.tables)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(*openable(space, role))
        .order_by(Document.created_at, Document.id)
    )
    if documents:
        query = query.where(Document.id.in_(documents))
    rows = (await session.execute(query)).all()
    versions = {version: document for version, document, _ in rows}
    every_row = all(table_sql.complete(sheets) for *_, sheets in rows)
    if not versions:
        return None
    size = await session.scalar(
        select(func.sum(func.length(Chunk.text))).where(Chunk.version_id.in_(list(versions)))
    )
    if not size or size > most_chars:
        return None
    unread = await session.scalar(
        select(func.count())
        .select_from(Page)
        .where(Page.version_id.in_(list(versions)), Page.source == "skipped")
    )
    chunks = await session.scalars(
        select(Chunk)
        .where(Chunk.version_id.in_(list(versions)))
        .order_by(Chunk.page_start, Chunk.ordinal)
    )
    order = {version: n for n, version in enumerate(versions)}
    found = sorted(chunks, key=lambda c: order[c.version_id])
    kept = [c for c in found if not speaks_to_the_assistant(c.text)]
    return Whole(
        [(versions[c.version_id], c) for c in kept], not unread and every_row and kept == found
    )
