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
from app.rag import evidence
from app.rag.language import detect
from app.rag.search import find
from tests.test_table_search import Library, holds, real_model_only
from tests.test_translated_search import DOCUMENTS, SAVED, used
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
