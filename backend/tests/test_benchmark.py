"""Compares embedding models on Arabic, English and cross-language retrieval, and measures their
speed and memory on the CPU. Runs only with VR_BENCHMARK=1 and the model files in
VR_EMBEDDING_MODEL_DIR (fetched by the benchmark workflow), never on the laptop.

Pass marks, agreed before the first run and applied to BGE-M3 only:
  - hit@5 of at least 0.90 when question and passages share a language
  - hit@5 of at least 0.80 across languages
  - at least 5 passages a second for 700-character passages
Results are printed and written before any mark is checked, so a failing run still reports.
"""

import json
import os
import platform
import statistics
import time
from pathlib import Path

import numpy as np
import psutil
import pytest

from app.adapters.embedding_models import BGE_M3, MULTILINGUAL_E5_BASE, ModelSpec
from app.adapters.embeddings import FakeEmbedder, LocalOnnxEmbedder
from tests.benchmark_data import facts, long_passages

pytestmark = [
    pytest.mark.benchmark,
    pytest.mark.skipif(os.environ.get("VR_BENCHMARK") != "1", reason="set VR_BENCHMARK=1"),
]

SAME_LANGUAGE_HIT_AT_5 = 0.90
CROSS_LANGUAGE_HIT_AT_5 = 0.80
MIN_PASSAGES_PER_SECOND = 5
LANGUAGES = ("en", "ar")


def cpu_name() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


async def retrieval(embed_passages, embed_queries) -> dict[str, dict[str, float]]:
    """For each pair of question language and passage language: how often the right passage is
    first, and in the first five, and the mean reciprocal rank over the first ten."""
    items = facts()
    out = {}
    for passage_language in LANGUAGES:
        passages = np.array(await embed_passages([f.passage[passage_language] for f in items]))
        for question_language in LANGUAGES:
            questions = np.array(
                await embed_queries([f.question[question_language] for f in items])
            )
            ranking = np.argsort(-(questions @ passages.T), axis=1)
            where = [int(np.where(ranking[i] == i)[0][0]) for i in range(len(items))]
            out[f"{question_language}->{passage_language}"] = {
                "hit@1": sum(w == 0 for w in where) / len(where),
                "hit@5": sum(w < 5 for w in where) / len(where),
                "mrr@10": sum(1 / (w + 1) for w in where if w < 10) / len(where),
            }
    return out


async def speed(embedder) -> dict[str, float]:
    texts = long_passages("en", 32) + long_passages("ar", 32)
    await embedder.embed(texts[:4])  # The first call loads the model.
    started = time.perf_counter()
    await embedder.embed(texts)
    elapsed = time.perf_counter() - started
    single = []
    queries = [f.question[lang] for f in facts()[:15] for lang in LANGUAGES]
    for query in queries:
        started = time.perf_counter()
        await embedder.embed([query])
        single.append(time.perf_counter() - started)
    single.sort()
    return {
        "passages_per_second": round(len(texts) / elapsed, 2),
        "query_p50_ms": round(statistics.median(single) * 1000, 1),
        "query_p95_ms": round(single[int(len(single) * 0.95) - 1] * 1000, 1),
        "memory_after_mb": round(psutil.Process().memory_info().rss / 1048576),
    }


async def measure(name: str, embedder, queries) -> dict:
    results = {"model": name, "retrieval": await retrieval(embedder.embed, queries)}
    results["speed"] = await speed(embedder)
    return results


def save(text: str) -> None:
    Path(os.environ.get("VR_BENCHMARK_OUTPUT", "benchmark.json")).write_text(text, encoding="utf-8")


def local(spec: ModelSpec) -> LocalOnnxEmbedder:
    return LocalOnnxEmbedder(spec, Path(os.environ["VR_EMBEDDING_MODEL_DIR"]))


async def test_embedding_models_on_the_cpu():
    report = {
        "cpu": cpu_name(),
        "cpus": os.cpu_count(),
        "memory_total_mb": round(psutil.virtual_memory().total / 1048576),
        "facts": len(facts()),
        "models": [],
    }
    fake = FakeEmbedder()
    report["models"].append(await measure("fake (floor)", fake, fake.embed))
    # The smaller model first, so the memory shown for BGE-M3 is mostly its own.
    small = local(MULTILINGUAL_E5_BASE)
    report["models"].append(await measure(MULTILINGUAL_E5_BASE.name, small, small.embed_queries))
    del small
    big = local(BGE_M3)
    assert big.dimension == 1024
    report["models"].append(await measure(BGE_M3.name, big, big.embed_queries))

    text = json.dumps(report, indent=2, ensure_ascii=False)
    print("\n" + text)
    save(text)

    scores = report["models"][-1]["retrieval"]
    for pair, numbers in scores.items():
        same = pair.split("->")[0] == pair.split("->")[1]
        needed = SAME_LANGUAGE_HIT_AT_5 if same else CROSS_LANGUAGE_HIT_AT_5
        assert numbers["hit@5"] >= needed, f"{BGE_M3.name} {pair}: {numbers}"
    assert report["models"][-1]["speed"]["passages_per_second"] >= MIN_PASSAGES_PER_SECOND
