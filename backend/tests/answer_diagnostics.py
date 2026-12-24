"""Why did the sentence check stop an answer? For evaluation on the laptop only.

The app never saves or logs a rejected sentence, and nothing here changes that: this file is not
part of the app, and the app has no setting for it. It is run by hand:

    python -m tests.answer_diagnostics serve <policy.txt> <answers.jsonl>
    python -m tests.answer_diagnostics replay <answers.jsonl> <report.json>

`serve` runs the API and saves a model's whole answer, but only when every passage given to the
model is word for word from the made-up policy named on the command line. Any other question is
answered as usual and leaves no trace. The answer is still checked and stopped as in the app.
`replay` runs every check on every saved sentence, not only up to the first failure, and tries
two possible changes on them. It asks no language model.
"""

import asyncio
import json
import logging
import sys
import tempfile
from pathlib import Path

from app.rag import check
from app.rag.prompt import MAX_SENTENCES, NO_ANSWER
from app.rag.sentences import split


def _flat(text: str) -> str:
    return " ".join(text.split())


def _append(file: str, row: dict) -> None:
    with Path(file).open("a", encoding="utf-8") as out:
        out.write(json.dumps(row, ensure_ascii=False) + "\n")


def serve(policy_file: str, answers_file: str) -> None:
    import uvicorn

    from app.core.config import Settings
    from app.rag import pipeline

    if Settings().hosted:
        raise SystemExit("Never on a hosted instance")
    policy, original = _flat(Path(policy_file).read_text("utf-8")), pipeline.Pipeline._sentences

    async def recording(self, prepared):
        if not all(_flat(p.text) in policy for p in prepared.passages.values()):
            async for sentence in original(self, prepared):
                yield sentence
            return
        pieces = prepared.model.stream(prepared.request)
        try:
            answer = "".join([piece async for piece in pieces])
        finally:
            await pieces.aclose()
        row = {
            "provider": prepared.model.provider,
            "question": prepared.request.question,
            "answer": answer,
            "passages": [
                [p.number, p.text, [float(x) for x in p.vector]] for p in prepared.passages.values()
            ],
        }
        _append(answers_file, row)
        for sentence in split(answer):
            yield sentence

    pipeline.Pipeline._sentences = recording
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    uvicorn.run("app.main:create_app", factory=True, host="127.0.0.1", port=8100)


async def look(sentence, question, passages, embedder, verifier) -> dict:
    """Every check on its own, what triggered it, and the two possible changes."""
    limits, proof = embedder.thresholds, verifier.thresholds
    verdict = await check.check_sentence(sentence, passages, embedder, limits, verifier, proof)
    row = {"sentence": sentence, "stopped_by": verdict.code}
    cited = check.citations(sentence)
    if not cited or any(n not in passages for n in cited):
        return row
    claim, sources = check.without_marks(sentence), [passages[n] for n in cited]
    joined = "\n".join(p.text for p in sources)
    row["numbers"] = sorted(check.numbers(claim) - check.passage_numbers(joined))
    row["numbers_from_question"] = sorted(set(row["numbers"]) & check.numbers(question))
    in_claim, in_source = check._calendar(claim), check._calendar(joined)
    in_question = check._calendar(question)
    dates = [a - b for a, b in zip(in_claim, in_source, strict=True)]
    row["dates"] = [sorted(d) for d in dates]
    dates_echoed = all(d <= q for d, q in zip(dates, in_question, strict=True))
    known = set(check.words(joined))
    row["names"] = sorted(n for n in check.names(claim) if not set(check.words(n)) <= known)
    held = {f for w in check.words(joined) for f in check.forms(w)}
    asked = [w for w in check.content_words(claim) if w not in check.ANSWER_WORDS]
    row["missing_words"] = [w for w in asked if check.forms(w).isdisjoint(held)]
    row["words"] = support = check.word_support(asked, joined)

    vector = (await embedder.embed_queries([claim]))[0]
    language = check.detect(claim)
    same = [check.detect(p.text) == language for p in sources]
    cosines = [check._cosine(vector, p.vector) for p in sources]
    close = [
        c >= (limits.min_meaning if s else limits.min_meaning_cross)
        for c, s in zip(cosines, same, strict=True)
    ]
    row["cosine"] = cosines
    row["entailment"] = [
        max(await verifier.entailment([p.text, *split(p.text)], claim)) for p in sources
    ]
    before = verifier.cut if hasattr(verifier, "cut") else 0
    union = (await verifier.entailment([joined], claim))[0] if len(sources) > 1 else None
    if getattr(verifier, "cut", 0) > before:
        union = None  # Too long to read whole: never a pass.
    row["union"] = union

    # Change A, in its strict form: figures and days of the question may appear, and then a
    # passage in the sentence's language has to entail the sentence at the reworded value.
    high = proof.min_entailment_reworded or 1.1
    echoed = bool(row["numbers"] or any(dates))
    allowed = set(row["numbers"]) <= set(row["numbers_from_question"]) and dates_echoed
    row["echo_passes"] = verdict.passed or (
        echoed
        and allowed
        and not row["names"]
        and any(
            s and c and e >= high for s, c, e in zip(same, close, row["entailment"], strict=True)
        )
    )
    # The loose form: the usual values apply once the figures are allowed.
    usual = [
        c and e >= ((high if support < limits.min_support else proof.min_entailment) if s else 0.2)
        for s, c, e in zip(same, close, row["entailment"], strict=True)
    ]
    row["echo_loose_passes"] = verdict.passed or (
        echoed and allowed and not row["names"] and any(usual)
    )
    # Change B: the cited passages read as one, when each of them is close in meaning.
    needed = proof.min_entailment if all(same) else proof.min_entailment_cross
    if support < limits.min_support and any(same):
        needed = high
    structure = not (row["numbers"] or any(dates) or row["names"])
    row["union_passes"] = verdict.passed or (
        structure and all(close) and union is not None and union >= needed
    )
    return row


async def _replay(lines: list[str]) -> list[dict]:
    from app.adapters.embeddings import build_embedder
    from app.adapters.verifiers import build_verifier
    from app.core.config import Settings
    from tests.conftest import MASTER_KEY

    settings = Settings(
        _env_file=None,
        data_dir=Path(tempfile.mkdtemp()),
        master_key=MASTER_KEY,
        secret_key="test-secret-key-for-this-check-only",
    )
    embedder, verifier = build_embedder(settings), build_verifier(settings)
    report = []
    for line in lines:
        saved = json.loads(line)
        passages = {n: check.Passage(n, t, v) for n, t, v in saved["passages"]}
        rows = []
        for sentence in split(saved["answer"])[:MAX_SENTENCES]:
            if NO_ANSWER in sentence:
                rows.append({"sentence": NO_ANSWER, "stopped_by": "model_found_no_answer"})
                break
            rows.append(await look(sentence, saved["question"], passages, embedder, verifier))
        report.append({k: saved[k] for k in ("provider", "question")} | {"sentences": rows})
    return report


if __name__ == "__main__":
    if sys.argv[1] == "serve":
        serve(*sys.argv[2:4])
    else:
        found = asyncio.run(_replay(Path(sys.argv[2]).read_text("utf-8").splitlines()))
        Path(sys.argv[3]).write_text(json.dumps(found, ensure_ascii=False, indent=1), "utf-8")
