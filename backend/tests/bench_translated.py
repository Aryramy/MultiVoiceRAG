"""What each search found for the questions a real model translated, to compare ways of ranking
the two results together without searching again. Not a test of the app: nothing is asserted.

    pytest backend/tests/bench_translated.py -k "raw and plans"
"""

import json
import os
from pathlib import Path

import pytest

from app.db.models import Role
from app.db.session import Scope
from app.ingestion import chunking
from app.rag import evidence
from app.rag.language import detect
from app.rag.search import find
from tests.followup_set import TALKS
from tests.test_followup_search import FALSE
from tests.test_passage_cut import fill, let_through, site, wrong_sentences  # noqa: F401
from tests.test_table_search import Library, holds, real_model_only
from tests.test_translated_search import DOCUMENTS, SAVED, given, used
from tests.translated_set import AGREEMENTS, ASKED, PLANS


def save(name: str, rows: object) -> None:
    folder = os.environ.get("VR_TRANSLATED_OUTPUT", ".")
    Path(folder, f"translated-raw-{name}.json").write_text(json.dumps(rows), "utf-8")


@real_model_only
@pytest.mark.parametrize("group", [AGREEMENTS, PLANS])
async def test_raw(group, own_database, tmp_path):
    library = Library(own_database[0], tmp_path)
    await library.open()
    ids = [await library.add(d.title, d.docx(), "docx") for d in DOCUMENTS[group]]
    await library.read()
    limits, rows = library.embedder.thresholds, {}

    async def look(asked, question: str, translated: bool) -> list[dict]:
        async with library.database.session(Scope(library.workspace_id)) as session:
            hits = await find(
                session,
                library.vectors,
                library.embedder,
                workspace_id=library.workspace_id,
                role=Role.ADMIN,
                question=question,
                translated=translated,
            )
        counting = evidence._counting(hits, question, limits)
        return [
            {
                "id": str(h.chunk.id),
                "language": detect(h.chunk.text),
                "right": h.document_id == ids[asked.doc] and holds(h.chunk.text, asked.row),
                "dense": h.dense,
                "score": h.score,
                "counts": n in counting,
            }
            for n, h in enumerate(hits)
        ]

    for asked in (a for a in ASKED if a.group == group and f"set:{a.id}" in SAVED):
        question, translated = used(f"set:{asked.id}", asked.question, asked.earlier)
        rows[asked.id] = {
            "language": detect(question),
            "own": await look(asked, question, False),
            "used": await look(asked, translated, True) if translated else [],
            "ideal": await look(asked, asked.ideal, True),
        }
    await library.close()
    save(group, rows)


@real_model_only
async def test_raw_worse(site, monkeypatch):  # noqa: F811
    """Which passages let the wrong sentences through."""
    workspace_id, where = await fill(site, monkeypatch, chunking.passages)
    site.embedder.thresholds = site.limits
    tried = [
        (t.id, FALSE[t.false], Role.ADMIN, *used(f"talk:{t.id}", t.question, t.earlier))
        for t in TALKS
        if t.false
    ]
    tried += [
        (w["id"], w["sentence"], w["role"], *used(f"wrong:{w['question']}", w["question"]))
        for w in wrong_sentences()
    ]
    rows = {}
    for name, sentence, role, question, translated in tried:
        for way, text in (("without", None), ("with", translated)):
            chosen = await given(site, question, text, workspace_id, role)
            rows[f"{name} {way}"] = {
                "given": [[where[e.hit.chunk.id], detect(e.hit.chunk.text)] for e in chosen],
                "cites": await let_through(site, sentence, chosen),
            }
    save("worse", rows)
