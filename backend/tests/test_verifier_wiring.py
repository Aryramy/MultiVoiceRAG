"""Read-only facts about a real entailment model: its tensor names and labels, how a pair is
encoded, that a long passage is cut and the sentence is not, how long a first sentence takes, and
how the rejected tuning sentences score against only the sentence that holds their fact. It
changes no threshold and uses tuning items only.

Runs with VR_RAG_EVAL=1 in GitHub Actions only.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.adapters.verifiers import build_verifier
from app.core.config import Settings
from tests import rag_set
from tests.conftest import MASTER_KEY
from tests.test_benchmark import cpu_name
from tests.test_verifier_cost import percentiles

PASSAGE = "The pool closes for maintenance every January."
SENTENCE = "المسبح مغلق للصيانة في يناير."
# Cross-language tuning items the entailment check rejected, with the one sentence of the
# document that holds each fact.
REJECTED = {
    "bank-limit-en": "الحد الأقصى للسحب اليومي من الصراف الآلي 10000 ريال.",
    "dental-ortho-ar": "Dr. Imogen Pryce leads the orthodontics team.",
    "garage-friday-en": "المركز مغلق يوم الجمعة.",
    "dental-parking-ar": "Patients park free for two hours on basement level B2.",
    "dental-hours-ar": (
        "Harbor Lane Dental Clinic is open from Saturday to Wednesday, 8:30 to 18:00."
    ),
}
FRESH_LOADS = 10
# Run in a new process, so the model is loaded and called for the first time. The operating
# system's file cache is warm, as it is on a server that has read the files before.
FIRST_SENTENCE = """
import asyncio, json, time
from app.adapters.verifiers import build_verifier
from tests.benchmark_data import long_passages
from tests.test_verifier_wiring import settings_in

async def main():
    verifier = build_verifier(settings_in("unused"))
    passages = long_passages("en", 2) + long_passages("ar", 1)
    times = [time.perf_counter()]
    if hasattr(verifier, "_load"):
        verifier._load()
    times.append(time.perf_counter())
    for sentence in ("The centre opens at eight.", "The pool closes in January."):
        await verifier.entailment(passages, sentence)
        times.append(time.perf_counter())
    print(json.dumps([b - a for a, b in zip(times, times[1:])]))

asyncio.run(main())
"""


def settings_in(folder) -> Settings:
    return Settings(
        _env_file=None,
        data_dir=Path(folder) / "data",
        database_url="sqlite+aiosqlite:///:memory:",
        master_key=MASTER_KEY,
        secret_key="test-secret-key-for-reset-links-only",
    )


def first_sentence_times() -> dict:
    runs = []
    for _ in range(FRESH_LOADS):
        done = subprocess.run(
            [sys.executable, "-c", FIRST_SENTENCE],
            cwd=Path(__file__).parents[1],
            capture_output=True,
            text=True,
            check=True,
        )
        runs.append(json.loads(done.stdout.strip().splitlines()[-1]))
    loading, first, second = (list(column) for column in zip(*runs, strict=True))
    return {
        name: percentiles(times) | {"max_ms": round(max(times) * 1000, 1)}
        for name, times in (
            ("load", loading),
            ("first_sentence", first),
            ("second_sentence", second),
        )
    }


def pair_encoding(verifier, tokenizer) -> dict:
    """The real token ids of one pair, beside each text encoded alone."""
    passage, sentence, pair = (
        list(found.ids)
        for found in tokenizer.encode_batch(
            [PASSAGE, SENTENCE, (PASSAGE, SENTENCE)], padding=None, truncation=None
        )
    )
    file = verifier._folder / verifier.spec.tokenizer_file
    special = {
        t["id"]: t["content"] for t in json.loads(file.read_text(encoding="utf-8"))["added_tokens"]
    }
    return {
        "pair_length": len(pair),
        "passage_alone_length": len(passage),
        "sentence_alone_length": len(sentence),
        "special_tokens_at": [[i, t, special[t]] for i, t in enumerate(pair) if t in special],
        "pair_starts_with_passage_alone": pair[: len(passage)] == passage,
        "pair_ends_with_sentence_alone": pair[len(passage) :] == sentence[1:],
    }


def long_passage_cut(verifier, tokenizer) -> dict:
    """A passage far over the limit, through the same code the check uses."""
    passage = " ".join([PASSAGE] * 400)
    alone, pair = (
        list(found.ids)
        for found in tokenizer.encode_batch(
            [SENTENCE, (passage, SENTENCE)], padding=None, truncation=None
        )
    )
    before = verifier.cut
    (ids,) = verifier._encode(tokenizer, [passage], SENTENCE)
    tail, limit = len(alone), verifier._max_tokens
    return {
        "max_tokens": limit,
        "uncut_length": len(pair),
        "cut_length": len(ids),
        "cuts_counted": verifier.cut - before,
        "passage_start_kept": ids[: limit - tail] == pair[: limit - tail],
        "sentence_and_separators_whole": ids[-tail:] == pair[-tail:],
    }


async def against_the_fact_alone(verifier) -> list[dict]:
    tuning = {i.id: i for i in rag_set.split()[0]}
    found = []
    for name, fact in REJECTED.items():
        item = tuning[name]  # A held-out item here would be an error, on purpose.
        document = rag_set.DOC_BY_KEY[item.doc].text
        assert fact in document, name
        whole, alone = await verifier.entailment([document, fact], item.answer)
        found.append({"id": name, "whole_passage": round(whole, 4), "fact_alone": round(alone, 4)})
    return found


def save(report: dict) -> None:
    path = Path(os.environ.get("VR_VERIFIER_WIRING_OUTPUT", "verifier-wiring.json"))
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


@pytest.mark.skipif(
    os.environ.get("VR_RAG_EVAL") != "1", reason="set VR_RAG_EVAL=1 (GitHub Actions only)"
)
async def test_wiring_of_the_entailment_model(tmp_path):
    verifier = build_verifier(settings_in(tmp_path))
    session, tokenizer, inputs, outputs = verifier._load()
    config = verifier._folder / verifier.spec.config_file
    report = {
        "verifier": verifier.model,
        "cpu": cpu_name(),
        "onnx_inputs": inputs,
        "onnx_outputs": outputs,
        "id2label": json.loads(config.read_text(encoding="utf-8"))["id2label"],
        "pair_encoding": pair_encoding(verifier, tokenizer),
        "long_passage": long_passage_cut(verifier, tokenizer),
        "rejected_items": await against_the_fact_alone(verifier),
        "fresh_loads": first_sentence_times(),
    }
    save(report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    assert report["pair_encoding"]["pair_starts_with_passage_alone"]
    assert report["pair_encoding"]["pair_ends_with_sentence_alone"]
    assert report["long_passage"]["passage_start_kept"]
    assert report["long_passage"]["sentence_and_separators_whole"]
