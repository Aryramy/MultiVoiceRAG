"""The entailment models we know, pinned to one revision with the size and hash of every file.

Both are binary ("entailment" or not): they give no separate contradiction score, so a
contradicted sentence is only stopped because no cited passage entails it. Weights are
Apache-2.0; the training data is listed in MEMORY.md (D081) and holds no non-commercial set.

Only `app.cli fetch-verifier-model` and the answer-quality workflow download anything.
"""

from dataclasses import dataclass

from app.adapters.embedding_models import RemoteFile


@dataclass(frozen=True)
class VerifierThresholds:
    """The lowest entailment probability at which a cited passage supports a sentence, tuned on
    the bilingual test set for one model. Presets may raise the values, never lower them."""

    min_entailment: float
    # When the passage is in another language than the sentence.
    min_entailment_cross: float
    # The probability at which a passage in the sentence's own language supports it although too
    # few of its words are there. None: never, which is the strictest.
    min_entailment_reworded: float | None = None

    def stricter(self, other: "VerifierThresholds") -> "VerifierThresholds":
        reworded = (self.min_entailment_reworded, other.min_entailment_reworded)
        return VerifierThresholds(
            max(self.min_entailment, other.min_entailment),
            max(self.min_entailment_cross, other.min_entailment_cross),
            None if None in reworded else max(reworded),
        )


@dataclass(frozen=True)
class VerifierSpec:
    name: str
    repo: str
    revision: str
    license: str
    files: tuple[RemoteFile, ...]
    model_file: str = "model_quantized.onnx"
    tokenizer_file: str = "tokenizer.json"
    config_file: str = "config.json"
    # The output column that means "the passage entails the sentence".
    entailment_index: int = 1
    # None: not tuned, so the model cannot be used for answering.
    thresholds: VerifierThresholds | None = None
    # What a preset's strict grounding raises them to. None: not measured, so not offered.
    strict: VerifierThresholds | None = None

    def url(self, file: RemoteFile) -> str:
        return f"https://huggingface.co/{self.repo}/resolve/{self.revision}/{file.path}"


_TOKENIZER = RemoteFile(
    "tokenizer.json",
    34_363_287,
    "aebee76d0312011b0d73b08a255d4d11d25c83e9639324870c7b916ea102e13e",
)

ZEROSHOT_SMALL = VerifierSpec(
    name="zeroshot-small",
    repo="Horizon-Labs/multilingual-zeroshot-small",
    revision="414e20d3dcea7913b217342cb7913bfde65a6537",
    license="Apache-2.0",
    files=(
        RemoteFile(
            "onnx/model_quantized.onnx",
            268_409_234,
            "0ac394942a086fb1c02beb0fde0357bf7f3bd739ca07af7fa6c9fa11c9c05512",
        ),
        _TOKENIZER,
        RemoteFile(
            "config.json",
            2_053,
            "3e5f7eebf8ddee141f092672ca5865b7741e64df974fbc68223c91da6cd74222",
        ),
    ),
    # Not tuned: it failed two marks on the tuning part (MEMORY.md, D084).
)

ZEROSHOT_BASE = VerifierSpec(
    name="zeroshot-base",
    repo="Horizon-Labs/multilingual-zeroshot-base",
    revision="8582927c912ea4256368afe4b4762e402d1ca53d",
    license="Apache-2.0",
    files=(
        RemoteFile(
            "onnx/model_quantized.onnx",
            641_125_912,
            "49498fdea5a13468ad4c2187fe51c925cf149b522ecd66c41f1005749ef3c4ed",
        ),
        _TOKENIZER,
        RemoteFile(
            "config.json",
            2_054,
            "2e2548d8faeda02604825e6cbb545fdd9a7a6e27805e1748dd6963459ab997d6",
        ),
    ),
    # Tuned on the tuning part with sentence-by-sentence scoring and frozen (D084).
    # The reworded value was set before it was measured (tests/test_reworded.py).
    thresholds=VerifierThresholds(
        min_entailment=0.60, min_entailment_cross=0.20, min_entailment_reworded=0.95
    ),
)

VERIFIERS = {spec.name: spec for spec in (ZEROSHOT_SMALL, ZEROSHOT_BASE)}
