"""The only module that talks to Qdrant. Nothing else may import qdrant_client.

Every call names its workspace, and search names the role too; a missing value raises an error,
never a wider search. A lease cannot protect Qdrant, so points carry the attempt that wrote them,
and search returns only points that match a committed chunk of a searchable version the role may
see. Leftovers of a crashed or stalled attempt can therefore exist but never be found.

Embedded Qdrant (no address set) allows one process at a time. Close the store to release its
folder: Windows cannot delete it while it is open.
"""

import asyncio
import threading
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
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


@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    document_id: uuid.UUID
    score: float


def vector_id(version_id: uuid.UUID, page: int, ordinal: int, attempt: int) -> uuid.UUID:
    """The same passage written by another attempt gets another point."""
    return uuid.uuid5(version_id, f"{page}/{ordinal}/{attempt}")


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
        self._ready: set[uuid.UUID] = set()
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
    def collection(space: EmbeddingSpace) -> str:
        return f"chunks_{space.id.hex}"

    async def prepare(self, space: EmbeddingSpace) -> None:
        """Create the space's collection, or check that the existing one has its dimension."""
        if space.id in self._ready:
            return
        name = self.collection(space)
        if not await self._call("collection_exists", name):
            await self._call(
                "create_collection",
                name,
                vectors_config=models.VectorParams(
                    size=space.embedding_dim, distance=models.Distance.COSINE
                ),
            )
            if self._url:
                # Embedded Qdrant has no indexes; a server needs them to filter quickly.
                for key, kind in (
                    ("workspace_id", models.KeywordIndexParams(type="keyword", is_tenant=True)),
                    ("version_id", models.PayloadSchemaType.KEYWORD),
                    ("page_start", models.PayloadSchemaType.INTEGER),
                    ("attempt", models.PayloadSchemaType.INTEGER),
                ):
                    await self._call("create_payload_index", name, key, field_schema=kind)
        size = (await self._call("get_collection", name)).config.params.vectors.size
        if size != space.embedding_dim:
            raise DimensionMismatch("The collection does not match its embedding space")
        self._ready.add(space.id)

    # Writing

    async def write(
        self, workspace_id: uuid.UUID, space: EmbeddingSpace, points: Sequence[Point]
    ) -> None:
        _require(workspace_id=workspace_id, space=space)
        if not points:
            return
        if any(len(p.vector) != space.embedding_dim for p in points):
            raise DimensionMismatch("A vector does not match its embedding space")
        await self.prepare(space)
        await self._call(
            "upsert",
            self.collection(space),
            [
                models.PointStruct(
                    id=str(p.vector_id),
                    vector=p.vector,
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
            [_match("workspace_id", str(workspace_id)), _match("version_id", str(version_id))],
        )

    async def _delete(self, space: EmbeddingSpace, conditions: list) -> None:
        await self.prepare(space)
        await self._call(
            "delete",
            self.collection(space),
            points_selector=models.FilterSelector(filter=models.Filter(must=conditions)),
            wait=True,
        )

    # Reading

    async def point_ids(
        self, workspace_id: uuid.UUID, space: EmbeddingSpace, version_id: uuid.UUID
    ) -> list[uuid.UUID]:
        """Every point of one version, leftovers included. For checks and deletion."""
        _require(workspace_id=workspace_id, space=space, version_id=version_id)
        await self.prepare(space)
        found, offset = [], None
        while True:
            points, offset = await self._call(
                "scroll",
                self.collection(space),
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
        limit: int = 10,
    ) -> list[Hit]:
        _require(workspace_id=workspace_id, role=role, space=space)
        scope = session.info.get("scope")
        if scope is None or scope.workspace_id != workspace_id:
            raise VectorAccessError("The session belongs to another workspace")
        if len(vector) != space.embedding_dim:
            raise DimensionMismatch("The question vector does not match its embedding space")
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
        await self.prepare(space)
        found = (
            await self._call(
                "query_points",
                self.collection(space),
                query=vector,
                query_filter=models.Filter(
                    must=[
                        _match("workspace_id", str(workspace_id)),
                        models.FieldCondition(
                            key="version_id",
                            match=models.MatchAny(any=[str(v) for v in versions]),
                        ),
                        models.FieldCondition(key="visibility", match=models.MatchAny(any=visible)),
                    ]
                ),
                limit=limit * EXTRA_RESULTS,
                with_payload=["document_id"],
            )
        ).points
        if not found:
            return []
        chunks = {
            chunk.vector_id: chunk
            for chunk in await session.scalars(
                select(Chunk).where(
                    Chunk.vector_id.in_([uuid.UUID(str(p.id)) for p in found]),
                    Chunk.version_id.in_(versions),
                )
            )
        }
        hits = []
        for point in found:
            chunk = chunks.get(uuid.UUID(str(point.id)))
            if chunk is not None:
                hits.append(Hit(chunk, uuid.UUID(point.payload["document_id"]), point.score))
        return hits[:limit]


def build_vector_store(settings: Settings) -> VectorStore:
    if settings.vector_store_url:
        return VectorStore(
            url=settings.vector_store_url,
            api_key=settings.vector_store_api_key.get_secret_value(),
        )
    return VectorStore(path=settings.data_dir / "qdrant")
