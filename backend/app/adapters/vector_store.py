"""The only module that talks to Qdrant. Nothing else may import qdrant_client.

Every call names its workspace, and search names the role too; a missing value raises an error,
never a wider search. A lease cannot protect Qdrant, so points carry the attempt that wrote them,
and search returns only points that match a committed chunk of a searchable version the role may
see. Leftovers of a crashed or stalled attempt can therefore exist but never be found.

Each workspace has its own collection per embedding space (from collection version 2). A point
holds a dense vector and a sparse vector of keyword terms (app.ingestion.keywords) that Qdrant
weighs by rarity within the collection, so word statistics never mix between customers. The
payload still carries the workspace, and every call still filters on it. Spaces of collection
version 1 used one shared collection with a dense vector only; they can only be emptied, by
deletion and by `app.cli reindex`.

Search runs the dense and the keyword query separately and merges them by score: cosine
similarity plus a small capped keyword boost (`fuse`). Each hit keeps its own cosine similarity
and keyword score, and its stored vector, for the evidence and sentence checks.

Embedded Qdrant (no address set) allows one process at a time. Close the store to release its
folder: Windows cannot delete it while it is open.
"""

import asyncio
import threading
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from qdrant_client import QdrantClient, models
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import (
    Chunk,
    Document,
    DocumentVersion,
    EmbeddingSpace,
    Role,
    VersionState,
    Visibility,
)

VISIBLE_TO = {
    Role.ADMIN: (Visibility.PUBLIC, Visibility.INTERNAL, Visibility.ADMIN_ONLY),
    Role.STAFF: (Visibility.PUBLIC, Visibility.INTERNAL),
    Role.CLIENT: (Visibility.PUBLIC,),
}
# Old attempts may leave points that are filtered out afterwards, so ask for some extra.
EXTRA_RESULTS = 2
DENSE = "dense"
WORDS = "words"
# Fusion is by score, not by rank: dense cosine plus a capped keyword boost (see `fuse`).
# Rank fusion cannot be used here: it adds a bonus for every list a passage appears in, and a
# question in one language shares no words with passages in another, so those passages never get
# the second bonus and sink below weak word matches in the question's own language (measured in
# the Phase 4 answer-quality run: the right Arabic passage, first by meaning, ranked 6th to 8th
# of 13 behind English passages that shared a word or two with an English question).
# The boost is 0 for a passage the keyword query did not find, and at most KEYWORD_BOOST for the
# best keyword match of this question, so words can break ties and lift an exact rare-term match
# over passages of similar meaning, but never bury a passage that is clearly closest in meaning.
KEYWORD_BOOST = 0.10
# The first collection version with one collection per workspace and keyword vectors.
HYBRID_VERSION = 2


class VectorAccessError(RuntimeError):
    """A call without its workspace or role, or outside the session's workspace."""


class DimensionMismatch(ValueError):
    """A vector or collection does not match its embedding space."""


@dataclass(frozen=True)
class Point:
    vector_id: uuid.UUID
    vector: list[float]
    document_id: uuid.UUID
    version_id: uuid.UUID
    visibility: str
    page_start: int
    page_end: int
    attempt: int
    # Keyword term ids and weights (app.ingestion.keywords.passage_terms).
    words: dict[int, float] = field(default_factory=dict)


@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    document_id: uuid.UUID
    # The fused score (`fuse`): higher is better, comparable only within one search.
    score: float
    # Cosine similarity of the question and the passage, from the stored vector.
    dense: float = 0.0
    # Qdrant's keyword score; 0 when the keyword query did not find the passage.
    keyword: float = 0.0
    vector: tuple[float, ...] = ()


def fuse(dense: dict[str, float], keyword: dict[str, float]) -> dict[str, float]:
    """One score per passage: its cosine similarity to the question, plus up to KEYWORD_BOOST for
    its keyword score relative to the best keyword score of this question. Passages the keyword
    query did not find get no boost, and are never ranked down for it."""
    best = max(keyword.values(), default=0.0)
    return {
        key: cosine + (KEYWORD_BOOST * min(1.0, keyword.get(key, 0.0) / best) if best > 0 else 0.0)
        for key, cosine in dense.items()
    }


def vector_id(version_id: uuid.UUID, page: int, ordinal: int, attempt: int) -> uuid.UUID:
    """The same passage written by another attempt gets another point."""
    return uuid.uuid5(version_id, f"{page}/{ordinal}/{attempt}")


def _sparse(words: dict[int, float]) -> models.SparseVector:
    keys = sorted(words)
    return models.SparseVector(indices=keys, values=[words[k] for k in keys])


def _match(key: str, value: object) -> models.FieldCondition:
    return models.FieldCondition(key=key, match=models.MatchValue(value=value))


def _require(**values: object) -> None:
    missing = [name for name, value in values.items() if value is None]
    if missing:
        raise VectorAccessError(f"Missing {', '.join(missing)}")


class VectorStore:
    def __init__(self, *, path: Path | None = None, url: str = "", api_key: str = "") -> None:
        if bool(path) == bool(url):
            raise ValueError("Give either a folder or a server address")
        self._path, self._url, self._api_key = path, url, api_key
        self._client: QdrantClient | None = None
        self._ready: set[tuple[uuid.UUID, uuid.UUID]] = set()
        # The embedded client is not built for calls from several threads at once.
        self._lock = threading.Lock()

    # Connection

    def _open(self) -> QdrantClient:
        if self._client is None:
            if self._path:
                self._path.mkdir(parents=True, exist_ok=True)
                self._client = QdrantClient(path=str(self._path))
            else:
                self._client = QdrantClient(url=self._url, api_key=self._api_key or None)
        return self._client

    async def _call(self, method: str, *args, **kwargs):
        def run():
            with self._lock:
                return getattr(self._open(), method)(*args, **kwargs)

        return await asyncio.to_thread(run)

    async def close(self) -> None:
        def run():
            with self._lock:
                if self._client is not None:
                    self._client.close()
                    self._client = None
                    self._ready.clear()

        await asyncio.to_thread(run)

    # Collections

    @staticmethod
    def collection(space: EmbeddingSpace, workspace_id: uuid.UUID) -> str:
        if space.collection_version < HYBRID_VERSION:
            return f"chunks_{space.id.hex}"
        return f"chunks_{space.id.hex}_{workspace_id.hex}"

    async def prepare(self, space: EmbeddingSpace, workspace_id: uuid.UUID) -> None:
        """Create the workspace's collection in this space, or check the existing one."""
        _require(workspace_id=workspace_id, space=space)
        if space.collection_version < HYBRID_VERSION:
            raise VectorAccessError("Spaces of collection version 1 can only be emptied")
        if (space.id, workspace_id) in self._ready:
            return
        name = self.collection(space, workspace_id)
        if not await self._call("collection_exists", name):
            await self._call(
                "create_collection",
                name,
                vectors_config={
                    DENSE: models.VectorParams(
                        size=space.embedding_dim, distance=models.Distance.COSINE
                    )
                },
                sparse_vectors_config={
                    WORDS: models.SparseVectorParams(modifier=models.Modifier.IDF)
                },
            )
            if self._url:
                # Embedded Qdrant has no indexes; a server needs them to filter quickly.
                for key, kind in (
                    ("workspace_id", models.PayloadSchemaType.KEYWORD),
                    ("version_id", models.PayloadSchemaType.KEYWORD),
                    ("page_start", models.PayloadSchemaType.INTEGER),
                    ("attempt", models.PayloadSchemaType.INTEGER),
                ):
                    await self._call("create_payload_index", name, key, field_schema=kind)
        vectors = (await self._call("get_collection", name)).config.params.vectors
        if not isinstance(vectors, dict) or vectors[DENSE].size != space.embedding_dim:
            raise DimensionMismatch("The collection does not match its embedding space")
        self._ready.add((space.id, workspace_id))

    async def _exists(self, space: EmbeddingSpace, workspace_id: uuid.UUID) -> bool:
        return bool(await self._call("collection_exists", self.collection(space, workspace_id)))

    # Writing

    async def write(
        self, workspace_id: uuid.UUID, space: EmbeddingSpace, points: Sequence[Point]
    ) -> None:
        _require(workspace_id=workspace_id, space=space)
        if not points:
            return
        if any(len(p.vector) != space.embedding_dim for p in points):
            raise DimensionMismatch("A vector does not match its embedding space")
        await self.prepare(space, workspace_id)
        await self._call(
            "upsert",
            self.collection(space, workspace_id),
            [
                models.PointStruct(
                    id=str(p.vector_id),
                    vector={DENSE: p.vector, WORDS: _sparse(p.words)},
                    payload={
                        "workspace_id": str(workspace_id),
                        "document_id": str(p.document_id),
                        "version_id": str(p.version_id),
                        "visibility": p.visibility,
                        "page_start": p.page_start,
                        "page_end": p.page_end,
                        "attempt": p.attempt,
                    },
                )
                for p in points
            ],
            wait=True,
        )

    async def remove_pages(
        self,
        workspace_id: uuid.UUID,
        space: EmbeddingSpace,
        version_id: uuid.UUID,
        first: int,
        last: int,
        attempt: int,
    ) -> None:
        """Before a batch is redone. Only this attempt's points and earlier ones: a stalled
        older worker must never remove what a newer one wrote."""
        _require(workspace_id=workspace_id, space=space, version_id=version_id, attempt=attempt)
        await self._delete(
            space,
            workspace_id,
            [
                _match("workspace_id", str(workspace_id)),
                _match("version_id", str(version_id)),
                models.FieldCondition(key="page_start", range=models.Range(gte=first, lte=last)),
                models.FieldCondition(key="attempt", range=models.Range(lte=attempt)),
            ],
        )

    async def remove_version(
        self, workspace_id: uuid.UUID, space: EmbeddingSpace, version_id: uuid.UUID
    ) -> None:
        _require(workspace_id=workspace_id, space=space, version_id=version_id)
        await self._delete(
            space,
            workspace_id,
            [_match("workspace_id", str(workspace_id)), _match("version_id", str(version_id))],
        )

    async def remove_others(
        self,
        workspace_id: uuid.UUID,
        space: EmbeddingSpace,
        version_id: uuid.UUID,
        keep: Sequence[uuid.UUID],
    ) -> None:
        """After a version was cut again: its points that no passage uses any more."""
        _require(workspace_id=workspace_id, space=space, version_id=version_id, keep=keep or None)
        kept = set(keep)
        unused = [p for p in await self.point_ids(workspace_id, space, version_id) if p not in kept]
        if unused:
            await self._delete(
                space,
                workspace_id,
                [
                    _match("workspace_id", str(workspace_id)),
                    _match("version_id", str(version_id)),
                    models.HasIdCondition(has_id=[str(p) for p in unused]),
                ],
            )

    async def _delete(
        self, space: EmbeddingSpace, workspace_id: uuid.UUID, conditions: list
    ) -> None:
        # A collection that was never made holds nothing to delete. Not made here, so deleting
        # from an old space never creates a collection in it.
        if not await self._exists(space, workspace_id):
            return
        await self._call(
            "delete",
            self.collection(space, workspace_id),
            points_selector=models.FilterSelector(filter=models.Filter(must=conditions)),
            wait=True,
        )

    # Reading

    async def point_ids(
        self, workspace_id: uuid.UUID, space: EmbeddingSpace, version_id: uuid.UUID
    ) -> list[uuid.UUID]:
        """Every point of one version, leftovers included. For checks and deletion."""
        _require(workspace_id=workspace_id, space=space, version_id=version_id)
        if not await self._exists(space, workspace_id):
            return []
        found, offset = [], None
        while True:
            points, offset = await self._call(
                "scroll",
                self.collection(space, workspace_id),
                scroll_filter=models.Filter(
                    must=[
                        _match("workspace_id", str(workspace_id)),
                        _match("version_id", str(version_id)),
                    ]
                ),
                limit=256,
                offset=offset,
                with_payload=False,
            )
            found.extend(uuid.UUID(str(p.id)) for p in points)
            if offset is None:
                return found

    async def search(
        self,
        session: AsyncSession,
        *,
        workspace_id: uuid.UUID,
        role: Role,
        space: EmbeddingSpace,
        vector: list[float],
        words: dict[int, float] | None = None,
        limit: int = 10,
    ) -> list[Hit]:
        """Passages of searchable versions this role may see, best first. With `words`, the
        keyword ranking is merged with the dense one."""
        _require(workspace_id=workspace_id, role=role, space=space)
        scope = session.info.get("scope")
        if scope is None or scope.workspace_id != workspace_id:
            raise VectorAccessError("The session belongs to another workspace")
        if len(vector) != space.embedding_dim:
            raise DimensionMismatch("The question vector does not match its embedding space")
        if space.collection_version < HYBRID_VERSION:
            raise VectorAccessError("Spaces of collection version 1 can only be emptied")
        visible = [v.value for v in VISIBLE_TO[Role(role)]]
        versions = (
            await session.scalars(
                select(DocumentVersion.id)
                .join(Document, Document.id == DocumentVersion.document_id)
                .where(
                    DocumentVersion.state == VersionState.SEARCHABLE.value,
                    DocumentVersion.embedding_space_id == space.id,
                    Document.visibility.in_(visible),
                    Document.deleted_at.is_(None),
                )
            )
        ).all()
        if not versions:
            return []
        if not await self._exists(space, workspace_id):
            return []
        name = self.collection(space, workspace_id)
        only_visible = models.Filter(
            must=[
                _match("workspace_id", str(workspace_id)),
                models.FieldCondition(
                    key="version_id", match=models.MatchAny(any=[str(v) for v in versions])
                ),
                models.FieldCondition(key="visibility", match=models.MatchAny(any=visible)),
            ]
        )
        common = {
            "query_filter": only_visible,
            "limit": limit * EXTRA_RESULTS,
            "with_payload": ["document_id"],
        }
        dense = (await self._call("query_points", name, query=vector, using=DENSE, **common)).points
        keyword = []
        if words:
            keyword = (
                await self._call("query_points", name, query=_sparse(words), using=WORDS, **common)
            ).points

        keyword_scores: dict[str, float] = {}
        payloads: dict[str, dict] = {}
        for ranking, scores in ((dense, None), (keyword, keyword_scores)):
            for point in ranking:
                key = str(point.id)
                payloads[key] = point.payload or {}
                if scores is not None:
                    scores[key] = point.score
        if not payloads:
            return []
        ids = [uuid.UUID(k) for k in payloads]
        chunks = {
            chunk.vector_id: chunk
            for chunk in await session.scalars(
                select(Chunk).where(Chunk.vector_id.in_(ids), Chunk.version_id.in_(versions))
            )
        }
        # Every candidate gets its own cosine from its stored vector, also one that only the
        # keyword query found, so the fused score compares like with like.
        candidates = [str(i) for i in ids if i in chunks]
        if not candidates:
            return []
        stored = {
            str(p.id): p.vector[DENSE]
            for p in await self._call(
                "retrieve", name, ids=candidates, with_payload=False, with_vectors=[DENSE]
            )
        }
        cosines = {
            key: sum(a * b for a, b in zip(vector, passage, strict=True))
            for key, passage in stored.items()
        }
        fused = fuse(cosines, {k: s for k, s in keyword_scores.items() if k in cosines})
        kept = sorted(fused, key=lambda k: (-fused[k], k))[:limit]
        return [
            Hit(
                chunk=chunks[uuid.UUID(key)],
                document_id=uuid.UUID(payloads[key]["document_id"]),
                score=fused[key],
                dense=cosines[key],
                keyword=keyword_scores.get(key, 0.0),
                vector=tuple(stored[key]),
            )
            for key in kept
        ]


def build_vector_store(settings: Settings) -> VectorStore:
    if settings.vector_store_url:
        return VectorStore(
            url=settings.vector_store_url,
            api_key=settings.vector_store_api_key.get_secret_value(),
        )
    return VectorStore(path=settings.data_dir / "qdrant")
