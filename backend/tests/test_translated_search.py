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
"""

import json
import os
from collections import defaultdict
from pathlib import Path

import pytest

from app.db.models import Role
from app.db.session import Scope
from app.rag import evidence
from app.rag.search import find
from app.rag.translate import accepted
from tests import fleet_set, table_crowd
from tests.test_table_search import Library, holds, real_model_only
from tests.translated_set import AGREEMENTS, ASKED, BY_ID, PLANS

ACROSS = 0.80
DOCUMENTS = {AGREEMENTS: table_crowd.AGREEMENTS, PLANS: fleet_set.PLANS}


async def given(library: Library, question: str, translated: str | None) -> list:
    async with library.database.session(Scope(library.workspace_id)) as session:

        async def search(text: str, **more):
            return await find(
                session,
                library.vectors,
                library.embedder,
                workspace_id=library.workspace_id,
                role=Role.ADMIN,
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
    lost, missed = [], []
    for asked in (a for a in ASKED if a.group == group):
        counts = tally[f"{asked.kind} {asked.direction}"]
        counts["n"] += 1
        question = asked.complete or asked.question
        found = {}
        for way, translated in (("before", None), ("ideal", asked.ideal)):
            chosen = await given(library, question, translated)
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
    await library.close()
    report = {"group": group, "found": tally, "lost": lost, "missed": missed}
    print("\nTRANSLATED", json.dumps(report, indent=1))
    save(group, report)
    below = [
        name
        for name, c in tally.items()
        if "->" in name and "named" not in name and c["ideal"] / c["n"] < ACROSS
    ]
    assert not below
    assert not [i for i in lost if "->" not in BY_ID[i].direction]


# Without a model


def test_the_questions_can_be_measured():
    assert len(BY_ID) == len(ASKED)
    for asked in ASKED:
        said = "\n".join([*asked.earlier, asked.question])
        # No guard is in the way of the translation a person would write.
        assert accepted(asked.ideal, said, asked.language) == asked.ideal, asked.id
        assert (asked.kind == "follow_up") == bool(asked.earlier and asked.complete)
