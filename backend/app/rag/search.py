"""Hybrid search for one question: dense similarity and keyword terms, merged.

The vector-store module does the filtering by workspace, role, visibility and saved chunks.
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.embeddings import Embedder, current_space
from app.adapters.vector_store import Hit, VectorStore
from app.db.models import Role
from app.ingestion.keywords import query_terms, words
from app.rag.evidence import QUESTION_WORDS, SEARCH_LIMIT
from app.rag.language import detect, other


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
) -> list[Hit]:
    """The best `limit` passages, then the nearest ones in the other language that are not among
    them (app.rag.evidence keeps places for those). A question that was translated to search the
    documents in its new language finds only those."""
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
    )
