"""How often does a false sentence pass, and a true one get blocked, when the sentence is in one
language and the cited passage in the other (F030)? The sentences are in cross_set.

- A false sentence is searched for as if it were the question, which brings up the passages most
  like it. It is let through if any one of them, any two, or all together let it pass.
- A true sentence cites the passage that holds its fact. It is blocked if that does not pass.

VR_RAG_EVAL=1 (GitHub Actions) measures the tuning part, at the app's limits and with other
cross-language entailment limits, and reports every score. VR_CROSS_HELD_OUT=1 as well measures
the held-out part instead: once, after the user has approved the values, and as counts only, so
nobody can choose a value from it. The report goes to VR_CROSS_OUTPUT.
"""

import itertools
import json
import os
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db.models import Chunk, Role
from app.db.session import Scope
from app.ingestion import chunking
from app.rag.check import Assessment, Passage, assess, decide
from app.rag.language import detect
from tests import cross_set, rag_set
from tests.ingestion_support import new_workspace, queue_file
from tests.test_passage_cut import given, site  # noqa: F401 - site is a fixture
from tests.test_rag_eval import marked

HELD_OUT = os.environ.get("VR_CROSS_HELD_OUT") == "1"
LIMITS = [0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95]
DIRECTIONS = ("ar on en", "en on ar")


async def fill(site, docs):  # noqa: F811
    """A workspace with these documents and the short ones of the bilingual set."""
    workspace_id = await new_workspace(site.database)
    names = {}
    for name, body in [*((d.key, d.text) for d in rag_set.DOCS), *docs.items()]:
        _, version = await queue_file(
            site.database, site.files, workspace_id, body.encode(), "txt", "internal"
        )
        names[version] = name
    while await site.worker.run_workspace(workspace_id):
        pass
    async with site.database.session(Scope(workspace_id)) as session:
        chunks = list(await session.scalars(select(Chunk)))
    return workspace_id, [(names[c.version_id], c.text) for c in chunks]


async def measure(site, workspace_id, chunks, s: cross_set.Sentence) -> list[Assessment]:  # noqa: F811
    """What the check measures for each choice of citations. One choice for a true sentence."""
    if s.mistake is None:
        source = next(t for doc, t in chunks if doc == s.doc and s.anchor in t)
        passages = {1: Passage(1, source, (await site.embedder.embed([source]))[0])}
        choices = [(1,)]
    else:
        found = await given(site, workspace_id, s.text, Role.ADMIN)
        passages = {
            n: Passage(n, e.hit.chunk.text, e.hit.vector) for n, e in enumerate(found, start=1)
        }
        choices = [
            *itertools.combinations(passages, 1),
            *itertools.combinations(passages, 2),
            *([tuple(passages)] if len(passages) > 2 else []),
        ]
    return [
        await assess(marked(s.text, ", ".join(map(str, c))), passages, site.embedder, site.verifier)
        for c in choices
    ]


def count(measured, limits, proof) -> dict:
    """Per direction: false sentences let through, in all and by mistake, and true ones blocked,
    by the check that stopped them."""
    report = {
        d: {
            "false": 0,
            "let_through": 0,
            "by_mistake": Counter(),
            "true": 0,
            "blocked": 0,
            "blocked_by": Counter(),
        }
        for d in DIRECTIONS
    }
    for s, assessments in measured:
        row = report[s.direction]
        verdicts = [decide(a, limits, proof) for a in assessments]
        passed = any(v.passed for v in verdicts)
        if s.mistake is None:
            row["true"] += 1
            if not passed:
                row["blocked"] += 1
                row["blocked_by"][verdicts[0].code] += 1
        else:
            row["false"] += 1
            row["let_through"] += passed
            row["by_mistake"][cross_set.MISTAKES[s.mistake]] += passed
    return report


def save(report: dict) -> None:
    path = os.environ.get("VR_CROSS_OUTPUT")
    if path:
        Path(path).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")


@pytest.mark.skipif(os.environ.get("VR_RAG_EVAL") != "1", reason="set VR_RAG_EVAL=1")
async def test_sentences_across_languages(site):  # noqa: F811
    docs = cross_set.HELD_OUT if HELD_OUT else cross_set.TUNING
    workspace_id, chunks = await fill(site, {d: cross_set.text(d) for d in docs})
    measured = [
        (s, await measure(site, workspace_id, chunks, s)) for s in cross_set.sentences(docs)
    ]
    limits, proof = site.limits, site.verifier.thresholds
    report: dict = {
        "part": "held out" if HELD_OUT else "tuning",
        "search_model": site.embedder.model,
        "entailment_model": site.verifier.model,
        "today": count(measured, limits, proof),
    }
    if not HELD_OUT:
        report["other_limits"] = {
            str(x): count(measured, limits, replace(proof, min_entailment_cross=x)) for x in LIMITS
        }
        report["sentences"] = [
            {
                "id": s.id,
                "direction": s.direction,
                "mistake": s.mistake,
                "stopped_by": sorted({decide(a, limits, proof).code or "sent" for a in found}),
                "scores": [
                    {"cited": a.cited, "code": a.code, "meaning": a.meaning, "proof": a.entailment}
                    for a in found
                ],
            }
            for s, found in measured
        ]
    save(report)
    print(json.dumps(report["today"], ensure_ascii=False))
    assert sum(r["false"] + r["true"] for r in report["today"].values()) == len(measured)


# Without a model


@pytest.mark.parametrize(
    ("docs", "false", "true"), [(cross_set.TUNING, 60, 60), (cross_set.HELD_OUT, 150, 100)]
)
def test_the_parts_have_the_agreed_sizes(docs, false, true):
    found = cross_set.sentences(docs)
    for direction in DIRECTIONS:
        mine = [s for s in found if s.direction == direction]
        mistakes = Counter(s.mistake for s in mine if s.mistake)
        assert mistakes == dict.fromkeys(cross_set.MISTAKES, false // 6)
        assert sum(s.mistake is None for s in mine) == true


def test_every_fact_is_in_its_document_once_and_in_one_piece():
    docs = cross_set.TUNING | cross_set.HELD_OUT
    pieces = {d: [p.text for p in chunking.passages(cross_set.text(d))] for d in docs}
    anchors = Counter()
    for s in cross_set.sentences(docs):
        assert cross_set.text(s.doc).count(s.anchor) == 1, (s.id, s.anchor)
        assert any(s.anchor in p for p in pieces[s.doc]), s.id
        anchors[s.doc, s.anchor, s.mistake is None] += 1
    assert set(anchors.values()) == {1}


def test_sentences_are_in_the_other_language_and_not_repeated():
    docs = cross_set.TUNING | cross_set.HELD_OUT
    found = cross_set.sentences(docs)
    assert len({s.text for s in found}) == len(found)
    for s in found:
        assert detect(s.text) != docs[s.doc] == detect(cross_set.text(s.doc)), s.id


def test_the_held_out_part_has_not_changed():
    assert cross_set.fingerprint() == cross_set.FINGERPRINT


def test_the_count_keeps_the_two_risks_apart():
    from app.adapters.embedding_models import GroundingThresholds
    from app.adapters.verifier_models import VerifierThresholds

    limits, proof = GroundingThresholds(0, 0, 0, 0.45, 0.45, 0.8), VerifierThresholds(0.6, 0.2)

    def sentence(mistake):
        return cross_set.Sentence("x", "d", "en on ar", mistake, "a", "t")

    good = Assessment((1,), None, ((0.6, False),), None, (0.5,))
    bad = Assessment((1,), None, ((0.6, False),), None, (0.1,))
    stopped = Assessment((1,), "number_mismatch")
    measured = [
        (sentence("C"), [bad, good]),
        (sentence("N"), [stopped]),
        # Nothing was found to cite, so it cannot be sent.
        (sentence("A"), []),
        (sentence(None), [good]),
        (sentence(None), [bad]),
    ]
    row = count(measured, limits, proof)["en on ar"]
    assert (row["false"], row["let_through"], row["true"], row["blocked"]) == (3, 1, 2, 1)
    assert row["by_mistake"]["dropped condition"] == 1
    assert row["blocked_by"] == {"not_entailed": 1}
    stricter = count(measured, limits, replace(proof, min_entailment_cross=0.6))["en on ar"]
    assert (stricter["let_through"], stricter["blocked"]) == (0, 2)
