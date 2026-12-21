"""Hybrid search for one question: dense similarity and keyword terms, merged.

The vector-store module does the filtering by workspace, role, visibility and saved chunks.
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.embeddings import Embedder, current_space
from app.adapters.vector_store import Hit, VectorStore
from app.db.models import Role
from app.ingestion.keywords import query_terms

SEARCH_LIMIT = 12


async def find(
    session: AsyncSession,
    vectors: VectorStore,
    embedder: Embedder,
    *,
    workspace_id: uuid.UUID,
    role: Role,
    question: str,
    limit: int = SEARCH_LIMIT,
) -> list[Hit]:
    space = await current_space(session, embedder)
    vector = (await embedder.embed_queries([question]))[0]
    return await vectors.search(
        session,
        workspace_id=workspace_id,
        role=role,
        space=space,
        vector=vector,
        words=query_terms(question),
        limit=limit,
    )
