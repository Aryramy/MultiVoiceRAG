"""Search finds the row of a table that a question is about (F032), with the real embedding model
and the evidence check at its frozen values.

One question about every row of the invented agreement (tests/table_set.py), read from its PDF.
Rows look alike and differ in a name, as in real tables, and the English and the Arabic half say
nearly the same. A question counts only if the passage with the right row is among those the
answer model would be given. The questions and the marks were written before the first run.

Runs with VR_RAG_EVAL=1 (GitHub Actions, real embedding model). With the fake embedder it is a
smoke run of the harness only.
"""

import json
import os
import re

import pytest

from app.adapters.embeddings import build_embedder
from app.adapters.files import build_files
from app.adapters.vector_store import build_vector_store
from app.core.config import Settings
from app.core.crypto import build_box
from app.db.models import Role
from app.db.session import Database, Scope
from app.ingestion.worker import build_worker
from app.rag import evidence
from app.rag.search import find
from tests import table_set
from tests.conftest import MASTER_KEY
from tests.ingestion_support import new_workspace, queue_file

# D071's marks for hit@5: within a language, and across languages.
MARKS = {"en": 0.90, "ar": 0.90, "ar->en": 0.80}
SERVICES = {
    "en": ("How long does {} take?", "What is the fee for {}?"),
    "ar": ("كم مدة خدمة {}؟", "كم رسوم خدمة {}؟"),
}
BRANCHES = {
    "en": (
        "When does the desk of the {} open?",
        "When does the desk of the {} close?",
        "What is the extension of the {}?",
    ),
    # The Arabic half has no list of branches, so the row is in the other language.
    "ar->en": (
        "متى يفتح مكتب {}؟",
        "متى يغلق مكتب {}؟",
        "ما رقم تحويلة {}؟",
    ),
}
OTHERS = [
    ("en", "How quickly do I get a first answer to an urgent complaint?", "Urgent"),
    ("en", "What is the time limit for the final answer to a normal complaint?", "Normal"),
    ("en", "Who handles complaints of low level?", "Low"),
    ("en", "Which extension is for lost property, and in which room is it?", "Lost property"),
    ("en", "Can I call the duty manager at night?", "Duty manager"),
    ("en", "What is the daily fine for an audio book returned late?", "Audio book"),
    ("en", "How many free days does a novel have?", "Novel"),
    ("ar", "ما مهلة الرد الأول على شكوى مستوى عاجل؟", "عاجل"),
    ("ar", "ما مهلة الرد النهائي على شكوى مستوى منخفض؟", "منخفض"),
    ("ar", "ما تحويلة المفقودات وفي أي غرفة؟", "المفقودات"),
    ("ar->en", "كم غرامة التأخير اليومية للكتاب الصوتي (audio book)؟", "Audio book"),
]


def squeezed(text: str) -> str:
    return re.sub(r"\s+", "", text)


def questions() -> list[tuple[str, str, tuple[str, ...]]]:
    """Direction, question, and the values of the row it is about."""
    rows = {row[0]: row for table in table_set.TABLES for row in table.rows if not table.merged}
    asked = [(direction, text, rows[name]) for direction, text, name in OTHERS]
    for language, table in (("en", table_set.SERVICES_EN), ("ar", table_set.SERVICES_AR)):
        for n, row in enumerate(table.rows):
            name = row[1].lower() if language == "en" else row[1]
            asked.append((language, SERVICES[language][n % 2].format(name), row))
    for direction, forms in BRANCHES.items():
        for n, row in enumerate(table_set.BRANCHES_EN.rows):
            asked.append((direction, forms[n % 3].format(row[0]), row))
    return asked


def holds(passage: str, row: tuple[str, ...]) -> bool:
    return any(
        line.startswith("|") and all(squeezed(value) in squeezed(line) for value in row)
        for line in passage.split("\n")
    )


@pytest.mark.skipif(
    os.environ.get("VR_RAG_EVAL") != "1", reason="set VR_RAG_EVAL=1 (GitHub Actions only)"
)
async def test_search_finds_the_row_of_a_table(own_database, tmp_path):
    url, _ = own_database
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        database_url=url,
        master_key=MASTER_KEY,
        secret_key="test-secret-key-for-reset-links-only",
        run_worker=False,
    )
    database, files = Database(url), build_files(settings)
    vectors, embedder = build_vector_store(settings), build_embedder(settings)
    worker = build_worker(
        settings, database, files, vectors, box=build_box(settings), embedder=embedder
    )
    workspace_id = await new_workspace(database)
    await queue_file(database, files, workspace_id, table_set.PDF.read_bytes(), "pdf")
    while await worker.run_workspace(workspace_id):
        pass

    tally: dict[str, dict[str, int]] = {}
    missed = []
    for direction, question, row in questions():
        async with database.session(Scope(workspace_id)) as session:
            hits = await find(
                session,
                vectors,
                embedder,
                workspace_id=workspace_id,
                role=Role.ADMIN,
                question=question,
            )
        given = evidence.select(hits, question, embedder.thresholds)
        right = [n for n, hit in enumerate(hits, 1) if holds(hit.chunk.text, row)]
        found = any(holds(e.hit.chunk.text, row) for e in given)
        counts = tally.setdefault(direction, {"n": 0, "given": 0, "hit@1": 0, "hit@5": 0})
        counts["n"] += 1
        counts["given"] += found
        counts["hit@1"] += right[:1] == [1]
        counts["hit@5"] += bool(right) and right[0] <= 5
        if not found:
            missed.append((direction, question, right[:1], len(given)))
    await vectors.close()
    await database.close()

    report = {"model": embedder.model, "found": tally, "missed": missed}
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if embedder.provider == "fake":
        return
    for direction, counts in tally.items():
        assert counts["given"] / counts["n"] >= MARKS[direction], (direction, counts)
