"""Text to vectors. Chosen by VR_EMBEDDING_BACKEND; nothing else checks which one is active."""

import hashlib
import math
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import EmbeddingBackend, Settings
from app.db.models import EmbeddingSpace
from app.ingestion.normalize import normalize

COLLECTION_VERSION = 1


class Embedder(Protocol):
    provider: str
    model: str
    dimension: int

    async def embed(self, texts: list[str]) -> list[list[float]]: ...


class FakeEmbedder:
    """Hashes words into a small vector, so texts sharing words come out close. For tests and
    the laptop only: it understands nothing, and it never calls anything outside."""

    provider = "fake"
    model = "hashed-words-1"
    dimension = 64

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._one(text) for text in texts]

    def _one(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        for word in normalize(text).split():
            digest = hashlib.blake2b(word.encode(), digest_size=8).digest()
            number = int.from_bytes(digest, "big")
            vector[number % self.dimension] += 1.0 if number >> 63 else -1.0
        length = math.sqrt(sum(x * x for x in vector))
        if length == 0:
            return [1.0] + [0.0] * (self.dimension - 1)
        return [x / length for x in vector]


def build_embedder(settings: Settings) -> Embedder:
    match settings.embedding_backend:
        case EmbeddingBackend.FAKE:
            return FakeEmbedder()


async def current_space(session: AsyncSession, embedder: Embedder) -> EmbeddingSpace:
    """The space this embedder's vectors live in, recorded once. Commits."""
    key = (
        EmbeddingSpace.embedding_provider == embedder.provider,
        EmbeddingSpace.embedding_model == embedder.model,
        EmbeddingSpace.embedding_dim == embedder.dimension,
        EmbeddingSpace.collection_version == COLLECTION_VERSION,
    )
    space = await session.scalar(select(EmbeddingSpace).where(*key))
    if space is None:
        session.add(
            EmbeddingSpace(
                embedding_provider=embedder.provider,
                embedding_model=embedder.model,
                embedding_dim=embedder.dimension,
                collection_version=COLLECTION_VERSION,
            )
        )
        try:
            await session.commit()
        except IntegrityError:
            # Another worker recorded it first.
            await session.rollback()
        space = await session.scalar(select(EmbeddingSpace).where(*key))
    await session.commit()
    return space
