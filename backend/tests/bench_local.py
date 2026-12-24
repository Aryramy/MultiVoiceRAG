"""Runs an entailment model over the verifier benchmark, on the CPU, in GitHub Actions only.

    python -m tests.bench_local --model zeroshot-base --sets cross older formats-try attacks

Each cited passage is scored whole and sentence by sentence, and the best score counts, as the
app does. No language rule is applied, so a table over many limits shows what the model can do
alone. For today's model it also reports today's whole check, rules included.
"""

import argparse
import asyncio
import json
import statistics
import time
from collections import Counter, defaultdict
from pathlib import Path

import psutil

from app.adapters.embedding_models import RemoteFile
from app.adapters.embeddings import build_embedder
from app.adapters.model_files import fetch_model
from app.adapters.verifier_models import ZEROSHOT_BASE, VerifierSpec
from app.adapters.verifiers import LocalOnnxVerifier
from app.core.config import Settings
from app.rag.check import Passage, check_sentence
from app.rag.sentences import split
from tests.bench_cases import SETS, Case, cases, crowded

LIMITS = [0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.99]

# Weights MIT (the original, MoritzLaurer/bge-m3-zeroshot-v2.0-c at 705510df, trained on MNLI,
# FEVER-NLI and synthetic text). This is the ONNX copy of another publisher, Apache-2.0.
BGE_ZEROSHOT = VerifierSpec(
    name="bge-m3-zeroshot-c",
    repo="protectai/MoritzLaurer-bge-m3-zeroshot-v2.0-c-onnx",
    revision="4213fae5f7f7583b619eb46b641949226fd6e6ea",
    license="MIT",
    files=(
        RemoteFile(
            "model.onnx",
            614_440,
            "372b8e913c93e0b40ce0dec040753e9ed25688e15e82ffe2cb702d55a480903e",
        ),
        RemoteFile(
            "model.onnx_data",
            2_271_092_752,
            "d8e8704de4d9459a1d2a6beb7d3ca2f31ac8e90f1c33c0e43cdef3b287afa489",
        ),
        RemoteFile(
            "tokenizer.json",
            17_083_071,
            "cdf8bde2c352a33f0587ca5079519bee68f5a8d6296b03fa387b455d38e8ab45",
        ),
        RemoteFile(
            "config.json",
            927,
            "bf462c34510e40892b06d662e04b4abdc8c6e90bef4e6aed2323c5d046ffb207",
        ),
    ),
    model_file="model.onnx",
    # The other way round from today's model.
    entailment_index=0,
)
MODELS = {s.name: s for s in (ZEROSHOT_BASE, BGE_ZEROSHOT)}


def sweep(scored: list[tuple[Case, float]]) -> dict:
    """For each limit and each set and pair: false sentences passed and true ones blocked."""
    table: dict = {}
    for limit in LIMITS:
        counts: dict = defaultdict(Counter)
        for case, score in scored:
            for key in (case.set, f"{case.set} | {case.pair}"):
                row = counts[key]
                row["true" if case.true else "false"] += 1
                if case.true:
                    row["true_blocked"] += score < limit
                else:
                    row["false_passed"] += score >= limit
        table[str(limit)] = {k: dict(v) for k, v in sorted(counts.items())}
    return table


async def today(found: list[Case], settings: Settings, verifier: LocalOnnxVerifier) -> dict:
    embedder = build_embedder(settings)
    counts: dict = defaultdict(Counter)
    for case in found:
        vectors = await embedder.embed([s.text for s in case.sources])
        passages = {
            s.number: Passage(s.number, s.text, v)
            for s, v in zip(case.sources, vectors, strict=True)
        }
        verdict = await check_sentence(
            f"{case.claim.text} [{', '.join(map(str, case.claim.cited))}]",
            passages,
            embedder,
            embedder.thresholds,
            verifier,
            verifier.thresholds,
        )
        for key in (case.set, f"{case.set} | {case.pair}"):
            row = counts[key]
            row["true" if case.true else "false"] += 1
            if case.true and not verdict.passed:
                row["true_blocked"] += 1
                row[f"blocked_by_{verdict.code}"] += 1
            if not case.true and verdict.passed:
                row["false_passed"] += 1
    return {k: dict(v) for k, v in sorted(counts.items())}


async def run(asked: argparse.Namespace) -> dict:
    settings = Settings()
    spec = MODELS[asked.model]
    directory = settings.embedding_model_dir
    if directory is None:
        raise SystemExit("Set VR_EMBEDDING_MODEL_DIR.")
    fetch_model(directory, spec, print)
    verifier = LocalOnnxVerifier(spec, directory)
    found = cases(tuple(asked.sets))
    if asked.mode == "crowded":
        found = crowded(found)
    process = psutil.Process()
    before = process.memory_info().rss
    await verifier.entailment(["Warm up."], "Warm up.")
    scored, seconds = [], []
    for case in found:
        started = time.monotonic()
        parts = [t for s in case.sources for t in (s.text, *split(s.text))]
        scored.append((case, max(await verifier.entailment(parts, case.claim.text))))
        seconds.append(time.monotonic() - started)
    report = {
        "model": spec.name,
        "mode": asked.mode,
        "added_mb": round((process.memory_info().rss - before) / 1e6),
        "p50_s": round(statistics.median(seconds), 2),
        "p95_s": round(sorted(seconds)[int(len(seconds) * 0.95)], 2),
        "model_alone": sweep(scored),
    }
    if spec is ZEROSHOT_BASE:
        report["today"] = await today(found, settings, verifier)
    if asked.out:
        rows = [{"id": c.id, "true": c.true, "score": round(s, 4)} for c, s in scored]
        asked.out.write_text(json.dumps({**report, "rows": rows}, indent=1), encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", choices=list(MODELS), required=True)
    parser.add_argument("--sets", nargs="+", choices=SETS, required=True)
    parser.add_argument("--mode", choices=("sentence", "crowded"), default="sentence")
    parser.add_argument("--out", type=Path)
    report = asyncio.run(run(parser.parse_args()))
    # One line for each limit, so the job log alone is enough to read the result.
    table = report.pop("model_alone")
    print(json.dumps(report))
    for limit, rows in table.items():
        print(limit, json.dumps(rows))


if __name__ == "__main__":
    main()
