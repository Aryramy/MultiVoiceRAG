"""The entailment check's code and rules, tested without a model: a stand-in session and
tokenizer. The real models run only in the answer-quality workflow."""

import dataclasses
import json
import re
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from app.adapters.embedding_models import GroundingThresholds, RemoteFile
from app.adapters.verifier_models import VERIFIERS, ZEROSHOT_SMALL, VerifierThresholds
from app.adapters.verifiers import (
    LocalOnnxVerifier,
    ModelNotInstalled,
    SimulatedVerifier,
    build_verifier,
)
from app.core.config import Settings, VerifierBackend
from app.rag.check import Assessment, Passage, check_sentence, decide
from tests.conftest import MASTER_KEY

LIMITS = GroundingThresholds(0.35, 0.20, 0.50, 0.50, 0.40, 0.0)
PROOF = VerifierThresholds(0.60, 0.30)


def settings_for(tmp_path: Path, **more) -> Settings:
    return Settings(
        _env_file=None,
        data_dir=tmp_path,
        database_url="sqlite+aiosqlite:///:memory:",
        master_key=MASTER_KEY,
        secret_key="test-secret-key-for-reset-links-only",
        **more,
    )


def test_the_backend_is_chosen_by_setting(tmp_path):
    assert isinstance(build_verifier(settings_for(tmp_path)), SimulatedVerifier)
    local = settings_for(tmp_path, verifier_backend=VerifierBackend.LOCAL)
    assert isinstance(build_verifier(local), LocalOnnxVerifier)
    with pytest.raises(ValueError, match="VR_VERIFIER_MODEL"):
        build_verifier(
            settings_for(tmp_path, verifier_backend=VerifierBackend.LOCAL, verifier_model="other")
        )


def test_models_are_pinned_and_open_source():
    for spec in VERIFIERS.values():
        assert re.fullmatch(r"[0-9a-f]{40}", spec.revision), spec.name
        assert spec.license == "Apache-2.0"
        assert all(f.sha256 and len(f.sha256) == 64 for f in spec.files)
        names = {f.name for f in spec.files}
        assert {spec.model_file, spec.tokenizer_file, spec.config_file} <= names


# The rule


def assessed(meaning, entailment, code=None, support=None) -> Assessment:
    return Assessment((1, 2)[: len(meaning)], code, meaning, support, entailment)


@pytest.mark.parametrize(
    ("meaning", "entailment", "code"),
    [
        (((0.9, True),), (0.60,), None),
        (((0.9, True),), (0.59,), "not_entailed"),
        # Another language has its own limits.
        (((0.45, False),), (0.30,), None),
        (((0.45, True),), (0.99,), "meaning_too_far"),
        # One passage must pass both: a close one and an entailing one do not add up.
        (((0.9, True), (0.1, True)), (0.1, 0.99), "not_entailed"),
        (((0.1, True), (0.9, True)), (0.1, 0.99), None),
    ],
)
def test_one_cited_passage_must_be_close_and_entail(meaning, entailment, code):
    verdict = decide(assessed(meaning, entailment), LIMITS, PROOF)
    assert verdict.code == code
    assert verdict.passed is (code is None)


def test_the_earlier_checks_still_stop_an_entailed_sentence():
    for bad in (
        assessed(((0.9, True),), (1.0,), code="number_mismatch"),
        assessed(((0.9, True),), (1.0,), support=-0.1),
    ):
        assert not decide(bad, LIMITS, PROOF).passed


def test_a_missing_score_is_an_error_not_a_pass():
    with pytest.raises(ValueError):
        decide(assessed(((0.9, True),), ()), LIMITS, PROOF)


def test_presets_can_only_tighten():
    assert PROOF.stricter(VerifierThresholds(0.1, 0.9)) == VerifierThresholds(0.60, 0.9)


REWORDED = VerifierThresholds(0.60, 0.30, 0.95)
HALF_THE_WORDS = GroundingThresholds(0.35, 0.20, 0.50, 0.50, 0.40, 0.80)


@pytest.mark.parametrize(
    ("proof", "meaning", "entailment", "passes"),
    [
        (PROOF, ((0.9, True),), (0.99,), False),  # Off unless a value is set.
        (REWORDED, ((0.9, True),), (0.95,), True),
        (REWORDED, ((0.9, True),), (0.94,), False),
        (REWORDED, ((0.4, True),), (0.99,), False),
        # A passage in another language cannot make up for the missing words.
        (REWORDED, ((0.9, True), (0.9, False)), (0.1, 0.99), False),
    ],
)
def test_reworded_sentences_need_much_stronger_proof(proof, meaning, entailment, passes):
    verdict = decide(assessed(meaning, entailment, support=0.5), HALF_THE_WORDS, proof)
    assert verdict.passed is passes
    assert passes or verdict.code == "words_unsupported"


def test_presets_can_only_tighten_the_reworded_value():
    assert REWORDED.stricter(PROOF).min_entailment_reworded is None
    assert PROOF.stricter(REWORDED).min_entailment_reworded is None
    higher = VerifierThresholds(0.1, 0.1, 0.99)
    assert REWORDED.stricter(higher).min_entailment_reworded == 0.99


class OnlyAlone:
    """Entails a passage only when it is the fact sentence by itself."""

    def __init__(self, fact):
        self.fact, self.asked = fact, []

    async def entailment(self, passages, sentence):
        self.asked.append(list(passages))
        return [0.9 if p == self.fact else 0.1 for p in passages]


class SameVector:
    async def embed_queries(self, texts):
        return [[1.0, 0.0] for _ in texts]


FACT = "The pool closes in January."
LONG = f"Breakfast starts at six. {FACT} Pets are welcome."


async def checked(verifier, vector=(1.0, 0.0), sentence=f"{FACT[:-1]} [1]."):
    passages = {1: Passage(1, LONG, vector)}
    return await check_sentence(sentence, passages, SameVector(), LIMITS, verifier, PROOF)


async def test_a_fact_among_other_sentences_is_found_sentence_by_sentence():
    verifier = OnlyAlone(FACT)
    assert (await checked(verifier)).passed
    assert verifier.asked == [[LONG], ["Breakfast starts at six.", FACT, "Pets are welcome."]]


async def test_no_sentence_that_entails_still_stops_the_answer():
    assert (await checked(OnlyAlone("something else"))).code == "not_entailed"


async def test_a_passage_that_passes_whole_or_is_too_far_is_not_split():
    passing = OnlyAlone(LONG)
    assert (await checked(passing)).passed
    far = OnlyAlone(FACT)
    assert (await checked(far, vector=(0.0, 1.0))).code == "meaning_too_far"
    assert len(passing.asked) == len(far.asked) == 1


# Running the model, with stand-ins


class PairTokenizer:
    """Like the real one: [0, passage, 2, sentence, 2] for a pair, [0, sentence, 2] alone.
    A passage is tokens of 7, a sentence tokens of 9, one for each character."""

    def encode_batch(self, inputs, padding=None, truncation=None):
        assert padding is None and truncation is None
        found = []
        for item in inputs:
            if isinstance(item, str):
                ids = [0, *[9] * len(item), 2]
            else:
                passage, sentence = item
                ids = [0, *[7] * len(passage), 2, *[9] * len(sentence), 2]
            found.append(SimpleNamespace(ids=ids))
        return found


class Session:
    """Gives each row these logits."""

    def __init__(self, logits):
        self.logits, self.feeds = logits, []

    def run(self, _, feed):
        self.feeds.append(feed)
        return [np.array(self.logits[: len(feed["input_ids"])], dtype=np.float32)]


def verifier_with(logits, max_tokens=1024):
    verifier = LocalOnnxVerifier(ZEROSHOT_SMALL, Path("."), max_tokens=max_tokens)
    session = Session(logits)
    verifier._loaded = (session, PairTokenizer(), ["input_ids", "attention_mask"], ["logits"])
    return verifier, session


async def test_scores_are_the_entailment_probability_of_each_pair():
    verifier, session = verifier_with([[0.0, 0.0], [-2.0, 2.0]])
    scores = await verifier.entailment(["ab", "abcdef"], "xy")
    assert scores == [pytest.approx(0.5), pytest.approx(1 / (1 + np.exp(-4)))]
    feed = session.feeds[0]
    assert feed["input_ids"].shape == (2, 11)
    assert feed["attention_mask"].sum(axis=1).tolist() == [7, 11]
    assert await verifier.entailment([], "xy") == []


async def test_a_long_passage_is_cut_and_the_sentence_is_kept_whole():
    verifier, session = verifier_with([[0.0, 1.0]], max_tokens=10)
    await verifier.entailment(["a" * 50], "xyz")
    assert session.feeds[0]["input_ids"][0].tolist() == [0, 7, 7, 7, 7, 2, 9, 9, 9, 2]
    assert verifier.cut == 1
    with pytest.raises(ValueError, match="too long"):
        await verifier.entailment(["a"], "x" * 20)


@pytest.mark.parametrize("logits", [[[float("nan"), 1.0]], [[1.0, 2.0, 3.0]]])
async def test_an_unexpected_answer_is_an_error(logits):
    verifier, _ = verifier_with(logits)
    with pytest.raises(ValueError):
        await verifier.entailment(["a"], "x")


async def test_a_missing_model_is_reported_not_guessed(tmp_path):
    with pytest.raises(ModelNotInstalled):
        await LocalOnnxVerifier(ZEROSHOT_SMALL, tmp_path).entailment(["a"], "x")


async def test_labels_other_than_expected_are_refused(tmp_path):
    config = json.dumps({"id2label": {"0": "entailment", "1": "not_entailment"}}).encode()
    contents = {"model_quantized.onnx": b"x", "tokenizer.json": b"x", "config.json": config}
    spec = dataclasses.replace(
        ZEROSHOT_SMALL,
        files=tuple(RemoteFile(name, len(data), None) for name, data in contents.items()),
    )
    folder = tmp_path / spec.name
    folder.mkdir()
    for name, data in contents.items():
        (folder / name).write_bytes(data)
    # The labels are read before the model is opened.
    with pytest.raises(ValueError, match="labels"):
        await LocalOnnxVerifier(spec, tmp_path).entailment(["a"], "x")
