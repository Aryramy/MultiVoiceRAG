"""Text to vectors. Chosen by VR_EMBEDDING_BACKEND; nothing else checks which one is active."""

import asyncio
import hashlib
import math
import threading
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.embedding_models import BGE_M3, MODELS, GroundingThresholds, ModelSpec
from app.adapters.model_files import is_complete, model_folder
from app.core.config import EmbeddingBackend, Settings
from app.db.models import EmbeddingSpace
from app.ingestion.normalize import normalize

# 2: one collection per workspace, with keyword vectors (app.adapters.vector_store). 3: table rows
# by themselves, below the title of their document (app.ingestion.index). Older spaces are emptied
# by `python -m app.cli reindex`.
COLLECTION_VERSION = 3


class Embedder(Protocol):
    provider: str
    model: str
    dimension: int
    # None: not tuned for answering; questions are then refused.
    thresholds: GroundingThresholds | None
    # None: strict grounding is not offered with this model.
    strict: GroundingThresholds | None

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Passages to be searched."""

    async def embed_queries(self, texts: list[str]) -> list[list[float]]:
        """Questions, and answer sentences checked against passages."""


class FakeEmbedder:
    """Hashes words into a small vector, so texts sharing words come out close. For tests and
    the laptop only: it understands nothing, and it never calls anything outside. It cannot
    connect two languages, so cross-language quality is measured only with the real model."""

    provider = "fake"
    model = "hashed-words-1"
    dimension = 64
    # Set by hand so tests can run the whole pipeline; they say nothing about answer quality.
    thresholds = GroundingThresholds(
        min_dense=0.35,
        min_dense_with_words=0.20,
        min_coverage=0.50,
        min_meaning=0.45,
        min_meaning_cross=0.45,
        min_support=0.60,
    )
    strict = GroundingThresholds(
        min_dense=0.60,
        min_dense_with_words=0.45,
        min_coverage=0.75,
        min_meaning=0.60,
        min_meaning_cross=0.60,
        min_support=0.80,
    )

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._one(text) for text in texts]

    async def embed_queries(self, texts: list[str]) -> list[list[float]]:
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


class ModelNotInstalled(Exception):
    """The model's files are not in the folder. Fetch them with `fetch-embedding-model`."""


class LocalOnnxEmbedder:
    """A model that runs inside this process, on the CPU, with ONNX Runtime. It makes no outside
    call, so `strict_local_only` never affects it and it needs no Permit. The model loads on
    first use; the first call after a start is slow and uses about the model's file size in RAM."""

    provider = "local"

    def __init__(
        self,
        spec: ModelSpec,
        directory: Path,
        *,
        threads: int = 0,
        batch_size: int = 16,
        max_tokens: int = 512,
    ) -> None:
        self.spec = spec
        self.model = spec.name
        self.dimension = spec.dimension
        self.thresholds, self.strict = spec.thresholds, spec.strict
        self._folder = model_folder(directory, spec)
        self._threads, self._batch_size, self._max_tokens = threads, batch_size, max_tokens
        self._loaded: tuple[Any, Any, list[str], list[str]] | None = None
        self._load_lock = threading.Lock()
        # What the last call used: an output the model already pooled, or the pooling named in the
        # spec applied to last_hidden_state. For checks and logs.
        self.pooled_from: str | None = None

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Passages to be searched."""
        return await asyncio.to_thread(self._embed, texts, self.spec.passage_prefix)

    async def embed_queries(self, texts: list[str]) -> list[list[float]]:
        """Questions. Some models want a different prefix for them."""
        return await asyncio.to_thread(self._embed, texts, self.spec.query_prefix)

    def _load(self) -> tuple[Any, Any, list[str], list[str]]:
        with self._load_lock:
            if self._loaded is None:
                if not is_complete(self._folder.parent, self.spec):
                    raise ModelNotInstalled(self.spec.name)
                # Imported here so a laptop without the optional packages can still start.
                import onnxruntime
                from tokenizers import Tokenizer

                options = onnxruntime.SessionOptions()
                options.intra_op_num_threads = self._threads
                session = onnxruntime.InferenceSession(
                    str(self._folder / self.spec.model_file),
                    options,
                    providers=["CPUExecutionProvider"],
                )
                # tokenizers 1.0 encodes through a compiled copy.
                tokenizer = Tokenizer.from_file(
                    str(self._folder / self.spec.tokenizer_file)
                ).compile()
                inputs = [i.name for i in session.get_inputs()]
                outputs = [o.name for o in session.get_outputs()]
                self._loaded = (session, tokenizer, inputs, outputs)
            return self._loaded

    def _embed(self, texts: list[str], prefix: str) -> list[list[float]]:
        if not texts:
            return []
        import numpy as np  # Part of the optional `embed` extra.

        session, tokenizer, input_names, output_names = self._load()
        pad_id = tokenizer.token_to_id("<pad>")
        if pad_id is None:
            raise ValueError("The tokenizer has no <pad> token")
        # Similar lengths together, so short texts are not padded to the longest one.
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        result: list[list[float] | None] = [None] * len(texts)
        for start in range(0, len(order), self._batch_size):
            indexes = order[start : start + self._batch_size]
            found = self._encode(tokenizer, [prefix + texts[i] for i in indexes])
            width = max(len(tokens) for tokens in found)
            ids = np.full((len(found), width), pad_id, dtype=np.int64)
            mask = np.zeros((len(found), width), dtype=np.int64)
            for row, tokens in enumerate(found):
                ids[row, : len(tokens)] = tokens
                mask[row, : len(tokens)] = 1
            feed = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in input_names:
                feed["token_type_ids"] = np.zeros_like(ids)
            answers = dict(zip(output_names, session.run(None, feed), strict=True))
            for row, index in zip(self._pool(answers, mask), indexes, strict=True):
                result[index] = row.tolist()
        return [row for row in result if row is not None]

    def _encode(self, tokenizer: Any, texts: list[str]) -> list[list[int]]:
        # No padding or truncation from the tokenizer file: both are done here.
        found = tokenizer.encode_batch(texts, padding=None, truncation=None)
        return [self._truncate(e.ids) for e in found]

    def io_names(self) -> tuple[list[str], list[str]]:
        _, _, inputs, outputs = self._load()
        return inputs, outputs

    def tokens(self, texts: list[str], prefix: str = "") -> list[list[int]]:
        """The token ids the model would see, for checks."""
        tokenizer = self._load()[1]
        return self._encode(tokenizer, [prefix + text for text in texts])

    def _truncate(self, tokens: list[int]) -> list[int]:
        """Cut to the model's limit but keep the closing token, which the model expects last.
        Done here because the tokenizer library's own truncation call has changed between
        versions."""
        if len(tokens) <= self._max_tokens:
            return tokens
        return [*tokens[: self._max_tokens - 1], tokens[-1]]

    def _pool(self, answers: dict[str, Any], mask: Any) -> Any:
        import numpy as np

        for name in ("dense_vecs", "sentence_embedding"):
            if name in answers:
                vectors = answers[name]
                self.pooled_from = name
                break
        else:
            hidden = answers.get("last_hidden_state", next(iter(answers.values())))
            self.pooled_from = (
                "last_hidden_state" if "last_hidden_state" in answers else "first output"
            )
            if self.spec.pooling == "cls":
                vectors = hidden[:, 0]
            else:
                weights = mask[:, :, None].astype(hidden.dtype)
                vectors = (hidden * weights).sum(axis=1) / np.maximum(weights.sum(axis=1), 1)
        if vectors.shape[-1] != self.dimension:
            raise ValueError(f"The model gave {vectors.shape[-1]} numbers, not {self.dimension}")
        length = np.linalg.norm(vectors, axis=1, keepdims=True)
        return vectors / np.maximum(length, 1e-12)


def build_embedder(settings: Settings) -> Embedder:
    match settings.embedding_backend:
        case EmbeddingBackend.FAKE:
            return FakeEmbedder()
        case EmbeddingBackend.LOCAL:
            spec = MODELS.get(settings.embedding_model)
            if spec is None or spec is not BGE_M3:
                raise ValueError(f"VR_EMBEDDING_MODEL must be {BGE_M3.name}")
            directory = settings.embedding_model_dir or settings.data_dir / "models"
            return LocalOnnxEmbedder(spec, directory, threads=settings.embedding_threads)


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
