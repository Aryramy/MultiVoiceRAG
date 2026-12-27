"""Search finds the row of a table that a question is about (F032), with the real embedding model
and the evidence check at its frozen values.

1. One question about every row of the invented agreement (tests/table_set.py), read from its PDF
   and alone in its workspace. Rows look alike and differ in a name, as in real tables, and the
   English and the Arabic half say nearly the same.
2. The same questions, and others, with twenty agreements more in the workspace
   (tests/table_crowd.py). "own" asks for a service that one agreement has, beside many with
   nearly the same name. "named" asks for a service that ten agreements have, and says whose.

A question counts only if the passage with the right row, of the right document, is among those
the answer model would be given. The questions and the marks were written before the first run.

Runs with VR_RAG_EVAL=1 (GitHub Actions, real embedding model). With the fake embedder it is a
smoke run of the harness only.
"""

import json
import os
import re
import uuid
from pathlib import Path

import pytest

from app.adapters.embeddings import build_embedder
from app.adapters.files import build_files
from app.adapters.vector_store import build_vector_store
from app.core.config import Settings
from app.core.crypto import build_box
from app.db.models import Document, Role
from app.db.session import Database, Scope
from app.ingestion.chunking import passages
from app.ingestion.inspect_file import MAX_PAGES
from app.ingestion.parse_file import extract
from app.ingestion.worker import build_worker
from app.rag import evidence
from app.rag.search import find
from tests import table_crowd, table_set
from tests.conftest import MASTER_KEY
from tests.ingestion_support import new_workspace, queue_file

# D071's marks for hit@5: within a language, and across languages.
MARKS = {"en": 0.90, "ar": 0.90, "ar->en": 0.80, "en->ar": 0.80}
# Below the mark, and known to be: among many documents, 37 and 36 of 50 were given when this was
# built, and the owner accepted that for now (D120, F039). The mark stays 0.80. These numbers only
# notice if it gets worse.
KNOWN_GAPS = {"own ar->en": 0.60, "own en->ar": 0.60}
Question = tuple[str, str, tuple[str, ...]]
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


def questions() -> list[Question]:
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


def crowd_questions(agreement: table_crowd.Agreement) -> list[tuple[str, Question]]:
    """Every fourth row of its own, in both languages, and every third one it shares."""
    here, there = ("ar", "en") if agreement.arabic else ("en", "ar")
    asked = []
    for n in range(0, table_crowd.ROWS, 4):
        row, other = agreement.own.rows[n], agreement.other_names[n]
        form = n // 4 % 2
        asked.append(("own", (here, SERVICES[here][form].format(row[0].lower()), row)))
        asked.append(
            ("own", (f"{there}->{here}", SERVICES[there][form].format(other.lower()), row))
        )
    for n, row in list(enumerate(agreement.shared.rows))[::3]:
        name = (
            f"{row[0]} في {agreement.library}"
            if agreement.arabic
            else f"{row[0]} at the {agreement.library}"
        )
        asked.append(("named", (here, SERVICES[here][n % 2].format(name), row)))
    return asked


class Library:
    """One workspace, and the documents in it."""

    def __init__(self, url: str, folder: Path) -> None:
        settings = Settings(
            _env_file=None,
            data_dir=folder / "data",
            database_url=url,
            master_key=MASTER_KEY,
            secret_key="test-secret-key-for-reset-links-only",
            run_worker=False,
        )
        self.database, self.files = Database(url), build_files(settings)
        self.vectors, self.embedder = build_vector_store(settings), build_embedder(settings)
        self.worker = build_worker(
            settings,
            self.database,
            self.files,
            self.vectors,
            box=build_box(settings),
            embedder=self.embedder,
        )
        self.tally: dict[str, dict[str, int]] = {}
        self.missed: list[tuple] = []

    async def open(self) -> None:
        self.workspace_id = await new_workspace(self.database)

    async def add(self, title: str, content: bytes, kind: str) -> uuid.UUID:
        document_id = uuid.uuid4()
        async with self.database.session(Scope(self.workspace_id)) as session:
            session.add(Document(id=document_id, title=title, visibility="internal"))
            await session.commit()
        await queue_file(
            self.database,
            self.files,
            self.workspace_id,
            content,
            kind,
            document_id=document_id,
        )
        return document_id

    async def read(self) -> None:
        while await self.worker.run_workspace(self.workspace_id):
            pass

    async def ask(self, kind: str, asked: Question, document_id: uuid.UUID) -> None:
        direction, question, row = asked
        async with self.database.session(Scope(self.workspace_id)) as session:
            hits = await find(
                session,
                self.vectors,
                self.embedder,
                workspace_id=self.workspace_id,
                role=Role.ADMIN,
                question=question,
            )

        def right(hit) -> bool:
            return hit.document_id == document_id and holds(hit.chunk.text, row)

        given = evidence.select(hits, question, self.embedder.thresholds)
        places = [n for n, hit in enumerate(hits, 1) if right(hit)]
        found = any(right(e.hit) for e in given)
        counts = self.tally.setdefault(
            f"{kind} {direction}", {"n": 0, "given": 0, "hit@1": 0, "hit@5": 0}
        )
        counts["n"] += 1
        counts["given"] += found
        counts["hit@1"] += places[:1] == [1]
        counts["hit@5"] += bool(places) and places[0] <= 5
        if not found:
            self.missed.append((kind, direction, question, places[:1], len(given)))

    async def close(self) -> None:
        await self.vectors.close()
        await self.database.close()

    def check(self) -> None:
        below = [n for n, c in self.tally.items() if c["given"] / c["n"] < MARKS[n.split()[1]]]
        report = {
            "model": self.embedder.model,
            "found": self.tally,
            "below_mark": below,
            "missed": self.missed,
        }
        print(json.dumps(report, indent=2, ensure_ascii=False))
        if self.embedder.provider == "fake":
            return
        short = {
            name: counts
            for name, counts in self.tally.items()
            if counts["given"] / counts["n"] < KNOWN_GAPS.get(name, MARKS[name.split()[1]])
        }
        assert not short


real_model_only = pytest.mark.skipif(
    os.environ.get("VR_RAG_EVAL") != "1", reason="set VR_RAG_EVAL=1 (GitHub Actions only)"
)


@real_model_only
async def test_search_finds_the_row_of_a_table(own_database, tmp_path):
    library = Library(own_database[0], tmp_path)
    await library.open()
    document_id = await library.add("Service agreement", table_set.PDF.read_bytes(), "pdf")
    await library.read()
    for asked in questions():
        await library.ask("alone", asked, document_id)
    await library.close()
    library.check()


@real_model_only
async def test_search_finds_the_row_among_many_documents(own_database, tmp_path):
    library = Library(own_database[0], tmp_path)
    await library.open()
    lantern = await library.add("Lantern Library agreement", table_set.PDF.read_bytes(), "pdf")
    added = [
        (agreement, await library.add(agreement.title, agreement.docx(), "docx"))
        for agreement in table_crowd.AGREEMENTS
    ]
    await library.read()
    for asked in questions():
        await library.ask("lantern", asked, lantern)
    for agreement, document_id in added:
        for kind, asked in crowd_questions(agreement):
            await library.ask(kind, asked, document_id)
    await library.close()
    library.check()


def test_the_crowd_is_read_row_by_row(tmp_path):
    """Without the search model: rows stay whole, and no name of a service is
    in two agreements."""
    names = [row[0] for a in table_crowd.AGREEMENTS for row in a.own.rows]
    names += [name for pair in table_crowd.SHARED for name in pair]
    names += [row[0] for table in table_set.TABLES for row in table.rows]
    names += [row[1] for t in (table_set.SERVICES_EN, table_set.SERVICES_AR) for row in t.rows]
    crowd = names[: 20 * table_crowd.ROWS + 20]
    assert len(set(crowd)) == len(crowd) and not set(crowd) & set(names[len(crowd) :])
    for service in range(len(table_crowd.SHARED)):
        for arabic in (False, True):
            values = [a.shared.rows[service] for a in table_crowd.AGREEMENTS if a.arabic == arabic]
            assert len(set(values)) == len(values)
    for agreement in (table_crowd.AGREEMENTS[0], table_crowd.AGREEMENTS[-1]):
        path = tmp_path / "agreement.docx"
        path.write_bytes(agreement.docx())
        _, items = extract(path, "docx", 1, MAX_PAGES)
        cut = [p.text for item in items for p in passages(item["text"])]
        for row in agreement.own.rows + agreement.shared.rows:
            assert sum(holds(text, row) for text in cut) == 1, row
