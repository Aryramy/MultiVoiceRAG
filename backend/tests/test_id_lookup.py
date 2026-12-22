"""Exact lookups by a rare ID still work with score-based fusion (D075).

Many passages say the same thing and differ only in their ID, so their meaning vectors are
nearly equal and the keyword boost has to pick the right one. The main test set cannot show
this: every ranking method scores 100% on it within one language. All text is invented.

Runs with VR_RAG_EVAL=1 (GitHub Actions, real embedding model). With the fake embedder it is a
smoke run of the harness only.
"""

import json
import os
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
from app.ingestion.worker import build_worker
from app.rag.search import find
from tests.conftest import MASTER_KEY
from tests.ingestion_support import new_workspace, queue_file

# D071's same-language mark for hit@5.
HIT_AT_5 = 0.90
# Numbers that differ from each other only in the order of their digits.
NUMBERS = [
    48213, 48231, 48123, 48132, 48312, 48321, 42813, 42831, 43812, 43821,
    41823, 41832, 41283, 41238, 41382, 41328, 42183, 42138, 42318, 42381,
    43128, 43182, 43218, 43281, 84213, 84231, 84123, 84132, 84312, 84321,
]  # fmt: skip
PASSAGE = {
    "en": "Work order WO-{n}: the technician inspects the water pump and files a short report.",
    "ar": "أمر العمل WO-{n}: يفحص الفني مضخة المياه ثم يرفع تقريرا قصيرا.",
}
QUESTION = {
    "en": "What does work order WO-{n} involve?",
    "ar": "ماذا يشمل أمر العمل WO-{n}؟",
}
ARABIC_DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")


def save(report: dict) -> None:
    path = Path(os.environ.get("VR_ID_LOOKUP_OUTPUT", "id-lookup.json"))
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")


@pytest.mark.skipif(
    os.environ.get("VR_RAG_EVAL") != "1", reason="set VR_RAG_EVAL=1 (GitHub Actions only)"
)
async def test_exact_id_lookups_survive_score_fusion(own_database, tmp_path):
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
    keys = {}
    for language, text in PASSAGE.items():
        for n in NUMBERS:
            async with database.session(Scope(workspace_id)) as session:
                document = Document(id=uuid.uuid4(), title=f"WO {language}", visibility="internal")
                session.add(document)
                await session.commit()
            keys[document.id] = (language, n)
            await queue_file(
                database,
                files,
                workspace_id,
                text.format(n=n).encode(),
                "txt",
                visibility="internal",
                document_id=document.id,
            )
    while await worker.run_workspace(workspace_id):
        pass

    asked = [
        (language, n, QUESTION[language].format(n=n)) for language in QUESTION for n in NUMBERS
    ]
    # Arabic-Indic digits in the question, Western ones in the document.
    asked += [
        ("ar_digits", n, QUESTION["ar"].format(n=str(n).translate(ARABIC_DIGITS))) for n in NUMBERS
    ]
    tally: dict[str, dict[str, int]] = {}
    for language, n, question in asked:
        wanted = (language.split("_")[0], n)
        async with database.session(Scope(workspace_id)) as session:
            hits = await find(
                session,
                vectors,
                embedder,
                workspace_id=workspace_id,
                role=Role.ADMIN,
                question=question,
                limit=500,
            )
        orders = {"fused": hits, "dense_only": sorted(hits, key=lambda h: -h.dense)}
        counts = tally.setdefault(language, {"n": 0})
        counts["n"] += 1
        for method, order in orders.items():
            found = [keys[h.document_id] for h in order[:5]]
            counts[f"{method}@1"] = counts.get(f"{method}@1", 0) + (found[:1] == [wanted])
            counts[f"{method}@5"] = counts.get(f"{method}@5", 0) + (wanted in found)
    await vectors.close()
    await database.close()

    report = {"model": embedder.model, "passages": len(keys), "lookups": tally}
    save(report)
    print(json.dumps(report, indent=2))
    if embedder.provider == "fake":
        return
    for language, counts in tally.items():
        assert counts["fused@5"] / counts["n"] >= HIT_AT_5, (language, counts)
        assert counts["fused@1"] >= counts["dense_only@1"], (language, counts)
