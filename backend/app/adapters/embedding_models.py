"""The embedding models we know, pinned to one revision with the size and hash of every file.

Only `app.cli fetch-embedding-model` and the benchmark workflow download anything; the worker
and the API never do. All files come from the model's own Hugging Face repository.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class RemoteFile:
    path: str  # In the repository.
    size: int
    sha256: str | None  # Known for the large (LFS) files; the pinned revision covers the rest.

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class GroundingThresholds:
    """Evidence and sentence-check limits for one embedding model. Similarities are cosines of
    this model's vectors, so every model needs its own values, tuned on the bilingual test set
    (backend/tests/rag_set.py) and recorded in MEMORY.md. Presets may raise them, never lower.
    """

    # A passage counts as evidence with this similarity to the question,
    min_dense: float
    # or with this lower similarity when it also holds this share of the question's words.
    min_dense_with_words: float
    min_coverage: float
    # An answer sentence must be this similar to a passage it cites, in the same language,
    min_meaning: float
    # or in another language.
    min_meaning_cross: float
    # The share of its content words a sentence must find in a cited passage of its own
    # language. Not model-specific, but tuned with the rest.
    min_support: float

    def stricter(self, other: "GroundingThresholds") -> "GroundingThresholds":
        """The higher value of each: how a preset may tighten the platform minimum."""
        return GroundingThresholds(
            *(max(a, b) for a, b in zip(self.as_tuple(), other.as_tuple(), strict=True))
        )

    def as_tuple(self) -> tuple[float, ...]:
        return (
            self.min_dense,
            self.min_dense_with_words,
            self.min_coverage,
            self.min_meaning,
            self.min_meaning_cross,
            self.min_support,
        )


@dataclass(frozen=True)
class ModelSpec:
    name: str
    repo: str
    revision: str
    license: str
    dimension: int
    # Which token's output stands for the whole text: the first one, or the average.
    pooling: str
    passage_prefix: str
    query_prefix: str
    files: tuple[RemoteFile, ...]
    model_file: str = "model.onnx"
    tokenizer_file: str = "tokenizer.json"
    # None: not tuned, so the model cannot be used for answering.
    thresholds: GroundingThresholds | None = None
    # What a preset's strict grounding raises them to. None: not measured, so not offered.
    strict: GroundingThresholds | None = None

    def url(self, file: RemoteFile) -> str:
        return f"https://huggingface.co/{self.repo}/resolve/{self.revision}/{file.path}"


BGE_M3 = ModelSpec(
    name="bge-m3",
    repo="BAAI/bge-m3",
    revision="5617a9f61b028005a4858fdac845db406aefb181",
    license="MIT",
    dimension=1024,
    pooling="cls",
    passage_prefix="",
    query_prefix="",
    files=(
        RemoteFile(
            "onnx/model.onnx",
            724_923,
            "f84251230831afb359ab26d9fd37d5936d4d9bb5d1d5410e66442f630f24435b",
        ),
        RemoteFile(
            "onnx/model.onnx_data",
            2_266_820_608,
            "1eebfb28493f67bba03ce0ef64bfdc7fc5a3bd9d7493f818bb1d78cd798416b4",
        ),
        RemoteFile("onnx/Constant_7_attr__value", 65_552, None),
        RemoteFile(
            "onnx/tokenizer.json",
            17_082_821,
            "6710678b12670bc442b99edc952c4d996ae309a7020c1fa0096dd245c2faf790",
        ),
    ),
    # Tuned on the tuning part of the bilingual set (D077), frozen with the entailment check
    # (D084). Meant to be used with that check, not without it.
    thresholds=GroundingThresholds(
        min_dense=0.45,
        min_dense_with_words=0.45,
        min_coverage=0.67,
        min_meaning=0.45,
        min_meaning_cross=0.45,
        min_support=0.80,
    ),
)

# A smaller model for the benchmark to compare against. Not offered as a backend.
MULTILINGUAL_E5_BASE = ModelSpec(
    name="multilingual-e5-base",
    repo="intfloat/multilingual-e5-base",
    revision="d128750597153bb5987e10b1c3493a34e5a4502a",
    license="MIT",
    dimension=768,
    pooling="mean",
    passage_prefix="passage: ",
    query_prefix="query: ",
    files=(
        RemoteFile(
            "onnx/model.onnx",
            1_110_059_084,
            "84a4d426f7e87a6bf5bf195f0bae2c4a7d15f675b23ca96f42fab8326d7a77aa",
        ),
        RemoteFile(
            "onnx/tokenizer.json",
            17_082_660,
            "62c24cdc13d4c9952d63718d6c9fa4c287974249e16b7ade6d5a85e7bbb75626",
        ),
    ),
)

MODELS = {spec.name: spec for spec in (BGE_M3, MULTILINGUAL_E5_BASE)}
