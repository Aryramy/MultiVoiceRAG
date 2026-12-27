"""What the search index holds of a passage. One place, for new documents and for `reindex`.

A passage of a table has rows that differ in a word or two. Read together they look like the rows
of any other such table, so each row is also indexed by itself, and a passage counts as its best
row (app.adapters.vector_store). The title of the document stands above every text whose words are
indexed: many documents never repeat in their tables whose table it is. The passage that is saved,
shown and cited stays as it is.
"""

import uuid
from collections.abc import Sequence

from app.adapters.embeddings import Embedder
from app.adapters.vector_store import Point, RowPoint
from app.db.models import Chunk
from app.ingestion.chunking import MIN_CHARS
from app.ingestion.keywords import passage_terms
from app.rag.language import detect


def split_rows(text: str) -> tuple[list[str], str]:
    """The table rows of a passage (app.ingestion.tables), and the text around them."""
    lines = text.split("\n")
    rows = [line for line in lines if line.startswith("|")]
    return rows, "\n".join(line for line in lines if not line.startswith("|"))


async def build_points(
    embedder: Embedder,
    chunks: Sequence[Chunk],
    *,
    title: str,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
    visibility: str,
    attempt: int,
) -> list[Point]:
    if not chunks:
        return []
    parts = [split_rows(c.text) for c in chunks]
    rows = [f"{title}\n{row}" for found, _ in parts for row in found]
    vectors = await embedder.embed([*(c.text for c in chunks), *rows])
    whole, row_vectors = vectors[: len(chunks)], iter(vectors[len(chunks) :])
    row_texts = iter(rows)
    points = []
    for chunk, vector, (found, around) in zip(chunks, whole, parts, strict=True):
        # A section title above rows says little by itself. A paragraph beside them does.
        text = chunk.text if not found else around if len(around) >= MIN_CHARS else ""
        points.append(
            Point(
                vector_id=chunk.vector_id,
                vector=vector,
                document_id=document_id,
                version_id=version_id,
                visibility=visibility,
                page_start=chunk.page_start,
                page_end=chunk.page_end,
                attempt=attempt,
                words=passage_terms(f"{title}\n{text}") if text else {},
                language=detect(chunk.text),
                rows=tuple(
                    RowPoint(next(row_vectors), passage_terms(next(row_texts))) for _ in found
                ),
            )
        )
    return points
