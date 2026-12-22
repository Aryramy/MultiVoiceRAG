"""What the entailment model costs beside the embedding model: memory, and time per sentence,
for the Phase 5 voice budget. Its own pytest run, so the memory figures start from a clean
process. It reports numbers and sets no limit.

Runs with VR_RAG_EVAL=1 in GitHub Actions only.
"""

import json
import os
import statistics
import time
from pathlib import Path

import pytest

from app.adapters.embeddings import build_embedder
from app.adapters.verifiers import build_verifier
from app.core.config import Settings
from app.rag.check import Passage, assess
from app.rag.sentences import split
from tests import rag_set
from tests.benchmark_data import long_passages
from tests.conftest import MASTER_KEY
from tests.test_benchmark import cpu_name

POOL = "The pool closes for maintenance every January."
POOL_AR = "يغلق المسبح للصيانة في شهر يناير من كل عام."
OTHER = "Breakfast is served from 6:30 in the Juniper Room."
OTHER_AR = "يقدم الإفطار من الساعة 6:30 في قاعة العرعر."
# (premise that says it, premise about something else, the sentence)
SANITY = {
    "en->en": (POOL, OTHER, "The pool is closed for maintenance in January."),
    "ar->ar": (POOL_AR, OTHER_AR, "المسبح مغلق للصيانة في يناير."),
    "en->ar": (POOL, OTHER, "المسبح مغلق للصيانة في يناير."),
    "ar->en": (POOL_AR, OTHER_AR, "The pool is closed for maintenance in January."),
}


def memory_mb() -> dict[str, int]:
    """Memory in use now and at its highest, from Linux."""
    found = {}
    for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
        name, _, value = line.partition(":")
        if name in ("VmRSS", "VmHWM"):
            found["now" if name == "VmRSS" else "peak"] = round(int(value.split()[0]) / 1024)
    return found


def percentiles(seconds: list[float]) -> dict[str, float]:
    ordered = sorted(seconds)
    return {
        "p50_ms": round(statistics.median(ordered) * 1000, 1),
        "p95_ms": round(ordered[int(len(ordered) * 0.95) - 1] * 1000, 1),
        "n": len(ordered),
    }


def save(report: dict) -> None:
    path = Path(os.environ.get("VR_VERIFIER_COST_OUTPUT", "verifier-cost.json"))
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")


@pytest.mark.skipif(
    os.environ.get("VR_RAG_EVAL") != "1", reason="set VR_RAG_EVAL=1 (GitHub Actions only)"
)
async def test_memory_and_time_beside_the_embedding_model(tmp_path):
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        database_url="sqlite+aiosqlite:///:memory:",
        master_key=MASTER_KEY,
        secret_key="test-secret-key-for-reset-links-only",
    )
    embedder, verifier = build_embedder(settings), build_verifier(settings)
    passages = long_passages("en", 8) + long_passages("ar", 8)
    vectors = await embedder.embed(passages)
    embedder_only = memory_mb()
    await verifier.entailment(passages[:3], "The centre opens at eight.")
    both = memory_mb()

    scores = {}
    for name, (says, other, sentence) in SANITY.items():
        found = await verifier.entailment([says, other], sentence)
        scores[name] = {"says_it": round(found[0], 4), "something_else": round(found[1], 4)}

    # Sentences of the tuning part only, against passages as long as the worker makes them.
    sentences = [i.answer for i in rag_set.split()[0]]
    cited = {count: [] for count in (1, 3)}
    whole = []
    for index, sentence in enumerate(sentences):
        for count, times in cited.items():
            chosen = [passages[(index + k) % len(passages)] for k in range(count)]
            started = time.perf_counter()
            await verifier.entailment(chosen, sentence)
            times.append(time.perf_counter() - started)
        # The whole check as the pipeline makes it, with one cited passage. The passage's own
        # text is the sentence's source here, so no structural check ends it early.
        passage = {1: Passage(1, sentence, vectors[0])}
        started = time.perf_counter()
        await assess(f"{sentence} [1]", passage, embedder, verifier)
        whole.append(time.perf_counter() - started)

    measured_memory = memory_mb()
    # The slowest path of the check: the whole passage is not enough, so its sentences are
    # scored too, in their own batch. For one cited passage and for three.
    fallback, pieces = {count: [] for count in (1, 3)}, []
    for index, sentence in enumerate(sentences):
        for count, times in fallback.items():
            chosen = [passages[(index + k) % len(passages)] for k in range(count)]
            parts = [split(p) for p in chosen]
            if count == 1:
                pieces.append(len(parts[0]))
            started = time.perf_counter()
            await verifier.entailment(chosen, sentence)
            for batch in parts:
                await verifier.entailment(batch, sentence)
            times.append(time.perf_counter() - started)

    report = {
        "verifier": verifier.model,
        "cpu": cpu_name(),
        "cpus": os.cpu_count(),
        "memory_mb": {
            "with_embedder": embedder_only,
            "with_both": both,
            "added_by_verifier": both["now"] - embedder_only["now"],
            "at_end": measured_memory,
        },
        "verifier_time_one_passage": percentiles(cited[1]),
        "verifier_time_three_passages": percentiles(cited[3]),
        "fallback_one_passage": percentiles(fallback[1]),
        "fallback_three_passages": percentiles(fallback[3]),
        "fallback_sentences_per_passage": round(statistics.mean(pieces), 1),
        "memory_after_fallback": memory_mb(),
        "whole_check_time_short_passage": percentiles(whole),
        "sanity": scores,
    }
    save(report)
    print(json.dumps(report, indent=2))
    # The wiring is right: a passage that says it scores above one that does not.
    for name in ("en->en", "ar->ar"):
        assert scores[name]["says_it"] > scores[name]["something_else"], (name, scores[name])
