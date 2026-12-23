"""Does a passage entail a sentence? Chosen by VR_VERIFIER_BACKEND; nothing else checks which
one is active. No language model is asked, and nothing leaves this process."""

import asyncio
import json
import threading
from pathlib import Path
from typing import Any, Protocol

from app.adapters.model_files import is_complete, model_folder
from app.adapters.verifier_models import VERIFIERS, VerifierSpec, VerifierThresholds
from app.core.config import Settings, VerifierBackend


class Verifier(Protocol):
    model: str
    # None: not tuned for answering; questions are then refused.
    thresholds: VerifierThresholds | None
    # None: strict grounding is not offered with this model.
    strict: VerifierThresholds | None

    async def entailment(self, passages: list[str], sentence: str) -> list[float]:
        """For each passage, the probability that it entails the sentence."""


class SimulatedVerifier:
    """Agrees to everything, so the structural and meaning checks alone decide. For the laptop
    and tests: it understands nothing, and the hosted service refuses to start with it."""

    model = "simulated"
    thresholds = VerifierThresholds(0.5, 0.5)
    strict = VerifierThresholds(0.8, 0.8)

    async def entailment(self, passages: list[str], sentence: str) -> list[float]:
        return [1.0] * len(passages)


class ModelNotInstalled(Exception):
    """The model's files are not in the folder. Fetch them with `fetch-verifier-model`."""


class LocalOnnxVerifier:
    """A model that runs inside this process, on the CPU, with ONNX Runtime. It makes no outside
    call, so `strict_local_only` never affects it and it needs no Permit. It loads on first use.
    Any failure raises, and the caller refuses."""

    def __init__(
        self,
        spec: VerifierSpec,
        directory: Path,
        *,
        threads: int = 0,
        max_tokens: int = 1024,
    ) -> None:
        self.spec = spec
        self.model = spec.name
        self.thresholds, self.strict = spec.thresholds, spec.strict
        self._folder = model_folder(directory, spec)
        self._threads, self._max_tokens = threads, max_tokens
        self._loaded: tuple[Any, Any, list[str], list[str]] | None = None
        self._load_lock = threading.Lock()
        # Pairs whose passage was cut to fit, since the start. A count only, never text.
        self.cut = 0

    async def entailment(self, passages: list[str], sentence: str) -> list[float]:
        return await asyncio.to_thread(self._entailment, passages, sentence)

    def _load(self) -> tuple[Any, Any, list[str], list[str]]:
        with self._load_lock:
            if self._loaded is None:
                if not is_complete(self._folder.parent, self.spec):
                    raise ModelNotInstalled(self.spec.name)
                config = json.loads(
                    (self._folder / self.spec.config_file).read_text(encoding="utf-8")
                )
                if config["id2label"][str(self.spec.entailment_index)] != "entailment":
                    raise ValueError("The model's labels are not the ones expected")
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
                tokenizer = Tokenizer.from_file(
                    str(self._folder / self.spec.tokenizer_file)
                ).compile()
                inputs = [i.name for i in session.get_inputs()]
                outputs = [o.name for o in session.get_outputs()]
                self._loaded = (session, tokenizer, inputs, outputs)
            return self._loaded

    def _encode(self, tokenizer: Any, passages: list[str], sentence: str) -> list[list[int]]:
        """Each passage paired with the sentence, passage first, as the model was trained. A pair
        over the limit loses the end of the passage, never any of the sentence. Cut here because
        the tokenizer library's own truncation call has changed between versions."""
        alone, *pairs = tokenizer.encode_batch(
            [sentence, *((passage, sentence) for passage in passages)],
            padding=None,
            truncation=None,
        )
        # The end of a pair is the separator, the sentence and the closing token: as long as
        # the sentence encoded alone.
        tail = len(alone.ids)
        if tail >= self._max_tokens:
            raise ValueError("The sentence is too long to check")
        found = []
        for pair in pairs:
            ids = list(pair.ids)
            if len(ids) > self._max_tokens:
                ids = ids[: self._max_tokens - tail] + ids[-tail:]
                self.cut += 1
            found.append(ids)
        return found

    def _entailment(self, passages: list[str], sentence: str) -> list[float]:
        if not passages:
            return []
        import numpy as np  # Part of the optional `embed` extra.

        session, tokenizer, input_names, output_names = self._load()
        found = self._encode(tokenizer, passages, sentence)
        width = max(len(ids) for ids in found)
        # Padding is hidden by the mask, so its id does not matter.
        ids = np.zeros((len(found), width), dtype=np.int64)
        mask = np.zeros((len(found), width), dtype=np.int64)
        for row, tokens in enumerate(found):
            ids[row, : len(tokens)] = tokens
            mask[row, : len(tokens)] = 1
        feed = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in input_names:
            feed["token_type_ids"] = np.zeros_like(ids)
        answers = dict(zip(output_names, session.run(None, feed), strict=True))
        logits = answers["logits"].astype(np.float64)
        if logits.shape != (len(found), 2) or not np.isfinite(logits).all():
            raise ValueError("The model gave an unexpected answer")
        logits -= logits.max(axis=1, keepdims=True)
        probabilities = np.exp(logits) / np.exp(logits).sum(axis=1, keepdims=True)
        return [float(p) for p in probabilities[:, self.spec.entailment_index]]


def build_verifier(settings: Settings) -> Verifier:
    match settings.verifier_backend:
        case VerifierBackend.SIMULATED:
            return SimulatedVerifier()
        case VerifierBackend.LOCAL:
            spec = VERIFIERS.get(settings.verifier_model)
            if spec is None:
                raise ValueError(f"VR_VERIFIER_MODEL must be one of {', '.join(VERIFIERS)}")
            directory = settings.embedding_model_dir or settings.data_dir / "models"
            return LocalOnnxVerifier(spec, directory, threads=settings.embedding_threads)
