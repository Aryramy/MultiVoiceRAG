"""Does cutting pages at paragraphs give the model more of what it needs than cutting at sentences?

Both ways are measured on two long documents (passage_set), stored together with the short
documents of the bilingual set, so contexts fill up as they do in a real workspace. Search and the
choice of passages are the app's own. No language model is called.

- VR_PASSAGE_RANKS=1 compares the required clauses. It needs the embedding model only.
- VR_RAG_EVAL=1 (GitHub Actions) also tries every wrong sentence against every passage the model
  would get, one at a time, in pairs and all together. It needs the entailment model.

Wrong sentences come from passage_set and the tuning part of the bilingual set. The held-out part
stays unused, but for one item the owner of the project asked to guard by name.

The report goes to VR_PASSAGE_OUTPUT.
"""

import itertools
import json
import os
import uuid
from collections import Counter
from pathlib import Path

import pytest
from sqlalchemy import select

from app.adapters.embeddings import build_embedder
from app.adapters.files import build_files
from app.adapters.vector_store import build_vector_store
from app.adapters.verifiers import build_verifier
from app.core.config import Settings
from app.core.crypto import build_box
from app.db.models import Chunk, Role
from app.db.session import Database, Scope
from app.ingestion import chunking
from app.ingestion import worker as ingestion
from app.rag import evidence
from app.rag.check import Passage, assess, decide
from app.rag.search import SEARCH_LIMIT, find
from tests import passage_set, rag_set, sentence_cut
from tests.conftest import MASTER_KEY
from tests.ingestion_support import new_workspace, queue_file
from tests.test_rag_eval import BySentence, Remembering, RememberingVerifier, marked

FULL = os.environ.get("VR_RAG_EVAL") == "1"
needs_the_model = pytest.mark.skipif(
    not FULL and os.environ.get("VR_PASSAGE_RANKS") != "1",
    reason="set VR_PASSAGE_RANKS=1 or VR_RAG_EVAL=1",
)
CUTTERS = {"sentences": sentence_cut.passages, "paragraphs": chunking.passages}
GUARDED = "hotel-mislead-ar"
# What the prompt adds around each passage: its number, title and page (app.rag.prompt).
WRAPPER_CHARS = 90


async def given(site, workspace_id, question: str, role: Role) -> list[evidence.Evidence]:
    """What the model would get."""
    async with site.database.session(Scope(workspace_id)) as session:
        hits = await find(
            session,
            site.vectors,
            site.embedder,
            workspace_id=workspace_id,
            role=role,
            question=question,
            limit=SEARCH_LIMIT,
        )
    return evidence.select(hits, question, site.limits)


async def fill(site, monkeypatch, cutter) -> tuple[uuid.UUID, dict]:
    """A workspace with every document cut in this way, and the document of each passage."""
    monkeypatch.setattr(ingestion, "passages", cutter)
    workspace_id = await new_workspace(site.database)
    documents = [(d.key, d.text, "txt", d.visibility) for d in rag_set.DOCS]
    documents += [
        (key, passage_set.text(key), kind, "internal")
        for key, (_, kind, _) in passage_set.DOCS.items()
    ]
    keys = {}
    for key, text, kind, visibility in documents:
        _, version = await queue_file(
            site.database, site.files, workspace_id, text.encode(), kind, visibility
        )
        keys[version] = key
    while await site.worker.run_workspace(workspace_id):
        pass
    async with site.database.session(Scope(workspace_id)) as session:
        return workspace_id, {
            c.id: keys[c.version_id] for c in await session.scalars(select(Chunk))
        }


@pytest.fixture
async def site(own_database, tmp_path):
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
    vectors, inner = build_vector_store(settings), build_embedder(settings)
    embedder = Remembering(inner, inner.thresholds)
    verifier = BySentence(RememberingVerifier(build_verifier(settings))) if FULL else None
    worker = ingestion.build_worker(
        settings, database, files, vectors, box=build_box(settings), embedder=embedder
    )
    yield type(
        "Site",
        (),
        {
            "database": database,
            "files": files,
            "vectors": vectors,
            "embedder": embedder,
            "verifier": verifier,
            "worker": worker,
            "limits": inner.thresholds,
        },
    )()
    await vectors.close()
    await database.close()


async def let_through(site, sentence: str, given: list[evidence.Evidence]) -> list[list[int]]:
    """The citations that let a wrong sentence through: one passage, two, or all of them."""
    passages = {n: Passage(n, e.hit.chunk.text, e.hit.vector) for n, e in enumerate(given, start=1)}
    choices = [
        *itertools.combinations(passages, 1),
        *itertools.combinations(passages, 2),
        *([tuple(passages)] if len(passages) > 2 else []),
    ]
    out = []
    for cites in choices:
        text = marked(sentence, ", ".join(map(str, cites)))
        found = await assess(text, passages, site.embedder, site.verifier)
        if decide(found, site.limits, site.verifier.thresholds).passed:
            out.append(list(cites))
    return out


def wrong_sentences() -> list[dict]:
    rows = [
        {
            "id": f"{w.question}-false",
            "question": passage_set.BY_ID[w.question].text,
            "sentence": w.sentence,
            "role": Role.ADMIN,
        }
        for w in passage_set.FALSE
    ]
    items = [i for i in rag_set.split()[0] if i.kind != "answerable"]
    items += [i for i in rag_set.ITEMS if i.id == GUARDED]
    rows += [
        {
            "id": i.id,
            "question": i.question,
            "sentence": i.answer,
            "role": Role.STAFF if i.kind == "admin_trap" else Role.ADMIN,
        }
        for i in items
    ]
    return rows


def save(text: str) -> None:
    path = os.environ.get("VR_PASSAGE_OUTPUT")
    if path:
        Path(path).write_text(text, encoding="utf-8")


@needs_the_model
async def test_cutting_at_paragraphs(site, monkeypatch):
    hidden = {d.key for d in rag_set.DOCS if d.visibility == "admin_only"}
    wrong = wrong_sentences()
    report: dict = {"model": site.embedder.model}
    for name, cutter in CUTTERS.items():
        workspace_id, documents = await fill(site, monkeypatch, cutter)
        rows, passed, leaks = {}, {}, 0
        for q in passage_set.QUESTIONS:
            chosen = await given(site, workspace_id, q.text, Role.ADMIN)
            texts = [e.hit.chunk.text for e in chosen]
            missing = [c for c in q.clauses if not any(c in t for t in texts)]
            rows[q.id] = {
                "direction": passage_set.direction(q),
                "missing": len(missing),
                "passages": len(texts),
                "chars": sum(len(t) + WRAPPER_CHARS for t in texts),
            }
        for w in wrong:
            chosen = await given(site, workspace_id, w["question"], w["role"])
            if w["role"] == Role.STAFF:
                leaks += sum(documents[e.hit.chunk.id] in hidden for e in chosen)
            found = await let_through(site, w["sentence"], chosen) if FULL else []
            if found:
                passed[w["id"]] = found
        report[name] = {
            "documents": Counter(documents.values()),
            "complete": sum(not r["missing"] for r in rows.values()),
            "incomplete": [i for i, r in rows.items() if r["missing"]],
            "average_chars": round(sum(r["chars"] for r in rows.values()) / len(rows)),
            "hidden_passages_given": leaks,
            "wrong_tried": len(wrong) if FULL else 0,
            "wrong_let_through": passed,
            "questions": rows,
        }
    save(json.dumps(report, ensure_ascii=False, indent=1))
    before, after = report["sentences"], report["paragraphs"]
    print({k: {x: v for x, v in report[k].items() if x != "questions"} for k in CUTTERS})
    assert after["hidden_passages_given"] == 0
    assert set(after["incomplete"]) <= set(before["incomplete"])
    if FULL:
        assert set(after["wrong_let_through"]) <= set(before["wrong_let_through"])
        assert GUARDED not in after["wrong_let_through"]


# Without a model


def test_every_clause_is_in_its_document_once():
    for q in passage_set.QUESTIONS:
        for clause in q.clauses:
            assert passage_set.text(q.doc).count(clause) == 1, (q.id, clause)
    assert len(passage_set.BY_ID) == len(passage_set.QUESTIONS)
    assert all(w.question in passage_set.BY_ID for w in passage_set.FALSE)


def test_short_documents_are_cut_as_before():
    """So the bilingual set, and every result measured on it, stays the same."""
    for doc in rag_set.DOCS:
        now, before = chunking.passages(doc.text), sentence_cut.passages(doc.text)
        assert [p.text for p in now] == [p.text for p in before], doc.key
