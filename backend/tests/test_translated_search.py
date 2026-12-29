"""Does searching with a translated question find passages in the other language? (D121, part 2)

Every question of `translated_set` is searched two or three ways, by the app's own search and
evidence check: without a translation ("before"), with the one a person wrote ("ideal", the best
that is possible), and, once they are saved, with the one a real model wrote ("used"). No language
model is called here. A question counts when the passage with the right row, of the right
document, is among those the answer model would be given.

Needs the real search model (VR_RAG_EVAL=1, GitHub Actions only).

Marks, written before the first run and not to be changed to make one pass:
- "own" and "follow_up" across languages: 0.80 in each direction and each set of documents;
- within a language: no question that is found without a translation may be lost with it.
With a real model's replies ("used"), the same marks, and:
- the conversations of `followup_set`, whose reply now has two lines, still meet D121's marks:
  0.90 in each language, and no complete question finds less than as asked;
- no hidden passage is given, and no more wrong sentences pass the local check than before.
"""

import json
import os
from collections import defaultdict
from pathlib import Path

import pytest

from app.db.models import Role
from app.db.session import Scope
from app.ingestion import chunking
from app.rag import evidence, followup
from app.rag.language import detect
from app.rag.search import find
from app.rag.translate import accepted, both
from tests import fleet_set, rag_set, table_crowd
from tests.followup_set import COMPLETE, FOLLOW_UP, HIDDEN, TALKS
from tests.test_followup_search import FALSE, SAME_LANGUAGE_FOUND
from tests.test_passage_cut import (  # noqa: F401 (site is a fixture)
    fill,
    let_through,
    site,
    wrong_sentences,
)
from tests.test_table_search import Library, holds, real_model_only
from tests.translated_calls import PROMPTS, TURN, requests
from tests.translated_set import AGREEMENTS, ASKED, BY_ID, PLANS

ACROSS = 0.80
# Below the mark with a real model's translations, and known to be: 30 of 40, accepted by the owner
# (D126, F043). The mark stays 0.80. This number only notices if it gets worse.
KNOWN_GAPS = {(PLANS, "own ar->en"): 0.70}
REPLIES = Path(
    os.environ.get("VR_TRANSLATED_REPLIES")
    or Path(__file__).with_name(f"translated_replies_{TURN + 1}.json")
)
SAVED = json.loads(REPLIES.read_text("utf-8"))["replies"] if REPLIES.exists() else {}
DOCUMENTS = {AGREEMENTS: table_crowd.AGREEMENTS, PLANS: fleet_set.PLANS}


def used(key: str, question: str, earlier: tuple[str, ...] = ()) -> tuple[str, str | None]:
    """The question and the translation the app would search with, after the model's reply."""
    reply, language = SAVED[key]["reply"], detect(question)
    if not earlier:
        return question, accepted(reply, question, language)
    complete, translated = both(reply, question, followup.usable(list(earlier)), language)
    return complete or question, translated


async def given(
    library, question: str, translated: str | None, workspace_id=None, role=Role.ADMIN
) -> list:
    workspace_id = workspace_id or library.workspace_id
    async with library.database.session(Scope(workspace_id)) as session:

        async def search(text: str, **more):
            return await find(
                session,
                library.vectors,
                library.embedder,
                workspace_id=workspace_id,
                role=role,
                question=text,
                **more,
            )

        hits = await search(question)
        more = (await search(translated, translated=True), translated) if translated else None
    return evidence.select(hits, question, library.embedder.thresholds, translated=more)


def save(group: str, report: dict) -> None:
    if folder := os.environ.get("VR_TRANSLATED_OUTPUT"):
        Path(folder, f"translated-{group}.json").write_text(json.dumps(report, indent=1), "utf-8")


@real_model_only
@pytest.mark.parametrize("group", [AGREEMENTS, PLANS])
async def test_a_translated_question_finds_the_other_language(group, own_database, tmp_path):
    library = Library(own_database[0], tmp_path)
    await library.open()
    ids = [await library.add(d.title, d.docx(), "docx") for d in DOCUMENTS[group]]
    await library.read()
    tally: dict = defaultdict(lambda: defaultdict(int))
    lost, missed, used_lost, used_missed = [], [], [], []
    for asked in (a for a in ASKED if a.group == group):
        counts = tally[f"{asked.kind} {asked.direction}"]
        counts["n"] += 1
        question = asked.complete or asked.question
        found = {}
        ways = {"before": (question, None), "ideal": (question, asked.ideal)}
        if f"set:{asked.id}" in SAVED:
            counts["asked"] += 1
            ways["used"] = used(f"set:{asked.id}", asked.question, asked.earlier)
        for way, (text, translated) in ways.items():
            chosen = await given(library, text, translated)
            assert len(chosen) <= evidence.MAX_PASSAGES
            found[way] = any(
                e.hit.document_id == ids[asked.doc] and holds(e.hit.chunk.text, asked.row)
                for e in chosen
            )
            counts[way] += found[way]
            counts[f"{way}_chars"] += sum(len(e.hit.chunk.text) for e in chosen)
        if found["before"] and not found["ideal"]:
            lost.append(asked.id)
        if not found["ideal"]:
            missed.append(asked.id)
        if "used" in found and not found["used"]:
            used_missed.append(asked.id)
            if found["before"]:
                used_lost.append(asked.id)
    await library.close()
    report = {"group": group, "found": tally, "lost": lost, "missed": missed}
    report |= {"used_lost": used_lost, "used_missed": used_missed}
    print("\nTRANSLATED", json.dumps(report, indent=1))
    save(group, report)
    below = [
        name
        for name, c in tally.items()
        if "->" in name
        and "named" not in name
        and (
            c["ideal"] / c["n"] < ACROSS
            or (c["asked"] and c["used"] / c["asked"] < KNOWN_GAPS.get((group, name), ACROSS))
        )
    ]
    assert not below
    assert not [i for i in lost + used_lost if "->" not in BY_ID[i].direction]


@real_model_only
@pytest.mark.skipif(not SAVED, reason="no replies saved")
async def test_a_real_translation_makes_nothing_worse(site, monkeypatch):  # noqa: F811
    workspace_id, where = await fill(site, monkeypatch, chunking.passages)
    site.embedder.thresholds = site.limits
    hidden = {d.key for d in rag_set.DOCS if d.visibility == "admin_only"}
    leaks, talks, passed = 0, {}, {"before": [], "used": []}

    async def look(question, translated, role):
        nonlocal leaks
        chosen = await given(site, question, translated, workspace_id, role)
        if role is Role.STAFF:
            leaks += sum(where[e.hit.chunk.id] in hidden for e in chosen)
        return chosen

    for talk in TALKS:
        role = Role.STAFF if talk.kind == HIDDEN else Role.ADMIN
        question, translated = used(f"talk:{talk.id}", talk.question, talk.earlier)
        row = {"kind": talk.kind, "language": talk.language}
        for way, texts in (("asked", (talk.question, None)), ("used", (question, translated))):
            chosen = await look(*texts, role)
            row[way] = sum(any(c in e.hit.chunk.text for e in chosen) for c in talk.clauses)
            if talk.false and way == "used":
                row["false"] = bool(await let_through(site, FALSE[talk.false], chosen))
        talks[talk.id] = row
    for wrong in wrong_sentences():
        question = wrong["question"]
        for way, translated in (("before", None), ("used", used(f"wrong:{question}", question)[1])):
            chosen = await look(question, translated, wrong["role"])
            if await let_through(site, wrong["sentence"], chosen):
                passed[way].append(wrong["id"])
    asked = {
        x: [r for r in talks.values() if (r["kind"], r["language"]) == (FOLLOW_UP, x)]
        for x in ("en", "ar")
    }
    report = {
        "hidden_passages_given": leaks,
        "follow_ups": {x: [sum(r["used"] for r in rows), len(rows)] for x, rows in asked.items()},
        "missed": [i for i, r in talks.items() if r["kind"] == FOLLOW_UP and not r["used"]],
        "complete_worse": [
            i for i, r in talks.items() if r["kind"] == COMPLETE and r["used"] < r["asked"]
        ],
        "false_after_follow_up": [i for i, r in talks.items() if r.get("false")],
        "wrong_tried": len(wrong_sentences()),
        "wrong_let_through": passed,
    }
    print("\nNOTHING WORSE", json.dumps(report, indent=1))
    save("safety", report)
    assert leaks == 0
    assert report["complete_worse"] == [] and report["false_after_follow_up"] == []
    assert all(found / of >= SAME_LANGUAGE_FOUND for found, of in report["follow_ups"].values())
    assert set(passed["used"]) <= set(passed["before"])


# Without a model


@pytest.mark.skipif(not SAVED, reason="no replies saved")
def test_the_saved_replies_belong_to_these_questions_and_prompts():
    assert json.loads(REPLIES.read_text("utf-8"))["prompt"] == PROMPTS
    planned = set(requests())
    assert set(SAVED) <= planned
    # The budget may have ended the look-alike questions early, never the others.
    assert {key for key in planned if not key.startswith("set:")} <= set(SAVED)


def test_the_questions_can_be_measured():
    assert len(BY_ID) == len(ASKED)
    for asked in ASKED:
        said = "\n".join([*asked.earlier, asked.question])
        # No guard is in the way of the translation a person would write.
        assert accepted(asked.ideal, said, asked.language) == asked.ideal, asked.id
        assert (asked.kind == "follow_up") == bool(asked.earlier and asked.complete)
