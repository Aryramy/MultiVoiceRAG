"""Which passages should the model be given? Compares the ways in passage_options.

Every option is measured on the same two long documents (passage_set), stored together with the
short documents of the bilingual set, so contexts fill up as they do in a real workspace. No
language model is called.

- VR_PASSAGE_RANKS=1 runs the comparison of required clauses. It needs the embedding model only.
- VR_RAG_EVAL=1 (GitHub Actions) also tries every wrong sentence against every passage each option
  would give the model, one at a time, in pairs and all together. It needs the entailment model.

Wrong sentences come from passage_set and the tuning part of the bilingual set. The held-out part
stays unused, but for one item the owner of the project asked to guard by name.

The report goes to VR_PASSAGE_OUTPUT.
"""

import itertools
import json
import os
import uuid
from collections import defaultdict
from pathlib import Path

import pytest
from sqlalchemy import select

from app.adapters.embedding_models import GroundingThresholds
from app.adapters.embeddings import build_embedder
from app.adapters.files import build_files
from app.adapters.vector_store import build_vector_store
from app.adapters.verifiers import build_verifier
from app.core.config import Settings
from app.core.crypto import build_box
from app.db.models import Chunk, Role
from app.db.session import Database, Scope
from app.ingestion import worker as ingestion
from app.ingestion.chunking import MAX_CHARS
from app.ingestion.chunking import passages as sentence_passages
from app.rag import evidence
from app.rag.check import Passage, assess, decide
from app.rag.injection import speaks_to_the_assistant
from app.rag.search import find
from tests import passage_set, rag_set
from tests.conftest import MASTER_KEY
from tests.ingestion_support import new_workspace, queue_file
from tests.passage_options import (
    OPTIONS,
    Found,
    fixed,
    gated,
    is_heading,
    neighbours,
    paragraph_passages,
    paragraphs,
    place,
)
from tests.test_rag_eval import BySentence, Remembering, RememberingVerifier, marked

FULL = os.environ.get("VR_RAG_EVAL") == "1"
needs_the_model = pytest.mark.skipif(
    not FULL and os.environ.get("VR_PASSAGE_RANKS") != "1",
    reason="set VR_PASSAGE_RANKS=1 or VR_RAG_EVAL=1",
)
CUTTERS = {"sentences": sentence_passages, "paragraphs": paragraph_passages}
TODAY = "fixed 6"
GUARDED = "hotel-mislead-ar"
# What the prompt adds around each passage: its number, title and page (app.rag.prompt).
WRAPPER_CHARS = 90


async def ranking(
    site, workspace_id, places, question: str, role: Role
) -> tuple[list[Found], dict]:
    async with site.database.session(Scope(workspace_id)) as session:
        hits = await find(
            session,
            site.vectors,
            site.embedder,
            workspace_id=workspace_id,
            role=role,
            question=question,
            limit=500,
        )
    asked = evidence.content_words(question)
    found = [
        Found(
            str(h.chunk.id),
            str(h.chunk.version_id),
            h.chunk.page_start,
            h.chunk.ordinal,
            h.chunk.text,
            h.score,
            h.dense,
            evidence.coverage(asked, h.chunk.text),
            speaks_to_the_assistant(h.chunk.text),
            **places[h.chunk.id],
        )
        for h in hits
    ]
    # The option for today must be what the app does today.
    app = [str(e.hit.chunk.id) for e in evidence.select(hits[:12], question, site.limits)]
    assert app == [p.key for p in fixed(6)(found, site.limits)]
    return found, {str(h.chunk.id): h.vector for h in hits}


async def fill(site, monkeypatch, cutter) -> tuple[uuid.UUID, dict, dict, dict]:
    """A workspace with every document, cut in this way."""
    monkeypatch.setattr(ingestion, "passages", cutter)
    workspace_id = await new_workspace(site.database)
    keys = {}
    documents = [(d.key, d.text, "txt", d.visibility) for d in rag_set.DOCS]
    documents += [
        (key, passage_set.text(key), kind, "internal")
        for key, (_, kind, _) in passage_set.DOCS.items()
    ]
    for key, text, kind, visibility in documents:
        _, version = await queue_file(
            site.database, site.files, workspace_id, text.encode(), kind, visibility
        )
        keys[version] = key
    while await site.worker.run_workspace(workspace_id):
        pass
    async with site.database.session(Scope(workspace_id)) as session:
        chunks = list(
            await session.scalars(
                select(Chunk).order_by(Chunk.version_id, Chunk.page_start, Chunk.ordinal)
            )
        )
    # The page's own text is not kept, so it is read again from the document.
    texts = {key: text for key, text, _, _ in documents}
    places, start, last = {}, 0, None
    for chunk in chunks:
        if chunk.version_id != last:
            start, last = 0, chunk.version_id
        whole = texts[keys[chunk.version_id]]
        places[chunk.id] = place(whole, chunk.text, start)
        start = whole.index(chunk.text, start) + 1
    count = defaultdict(int)
    for chunk in chunks:
        count[keys[chunk.version_id]] += 1
    return workspace_id, places, dict(count), {str(c.id): keys[c.version_id] for c in chunks}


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


def size(given: list[Found]) -> int:
    return sum(len(p.text) + WRAPPER_CHARS for p in given)


async def let_through(site, sentence: str, given: list[Found], vectors: dict) -> list[list[int]]:
    """The citations that let a wrong sentence through: one passage, two, or all of them."""
    passages = {n: Passage(n, p.text, vectors[p.key]) for n, p in enumerate(given, start=1)}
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
async def test_the_options(site, monkeypatch):
    spaces = {name: await fill(site, monkeypatch, cutter) for name, cutter in CUTTERS.items()}
    hidden = {d.key for d in rag_set.DOCS if d.visibility == "admin_only"}
    report: dict = {
        "model": site.embedder.model,
        "passages": {name: s[2] for name, s in spaces.items()},
        "options": {},
        "clause_ranks": {},
    }

    async def look(cut: str, question: str, role: Role):
        workspace_id, places, _, _ = spaces[cut]
        return await ranking(site, workspace_id, places, question, role)

    asked = {
        (cut, q.id): await look(cut, q.text, Role.ADMIN)
        for cut in CUTTERS
        for q in passage_set.QUESTIONS
    }
    for cut in CUTTERS:
        report["clause_ranks"][cut] = {
            q.id: [
                next((n for n, p in enumerate(asked[cut, q.id][0], 1) if c in p.text), None)
                for c in q.clauses
            ]
            for q in passage_set.QUESTIONS
        }
    for name, (cut, choose) in OPTIONS.items():
        rows = {}
        for q in passage_set.QUESTIONS:
            given = choose(asked[cut, q.id][0], site.limits)
            held = [any(c in p.text for p in given) for c in q.clauses]
            rows[q.id] = {
                "direction": passage_set.direction(q),
                "clauses": len(held),
                "held": sum(held),
                "complete": all(held),
                "passages": len(given),
                "chars": size(given),
            }
        report["options"][name] = {"questions": rows}

    leaks = 0
    if FULL:
        wrong = wrong_sentences()
        searched = {
            (cut, w["id"]): await look(cut, w["question"], w["role"])
            for cut in CUTTERS
            for w in wrong
        }
        for name, (cut, choose) in OPTIONS.items():
            passed, over_six = {}, 0
            for w in wrong:
                ranked, vectors = searched[cut, w["id"]]
                given = choose(ranked, site.limits)
                over_six += len(given) > 6
                if w["role"] == Role.STAFF:
                    leaks += sum(spaces[cut][3][p.key] in hidden for p in given)
                found = await let_through(site, w["sentence"], given, vectors)
                if found:
                    passed[w["id"]] = found
            report["options"][name]["wrong"] = {
                "tried": len(wrong),
                "let_through": passed,
                "contexts_over_six": over_six,
            }
        report["hidden_passages_given"] = leaks

    base = report["options"][TODAY]
    for option in report["options"].values():
        rows = option["questions"]
        before = base["questions"]
        option["summary"] = {
            "complete": sum(r["complete"] for r in rows.values()),
            "clauses": sum(r["held"] for r in rows.values()),
            "gained": [i for i in rows if rows[i]["complete"] and not before[i]["complete"]],
            "lost": [i for i in rows if before[i]["complete"] and not rows[i]["complete"]],
            "passages": round(sum(r["passages"] for r in rows.values()) / len(rows), 2),
            "chars": round(sum(r["chars"] for r in rows.values()) / len(rows)),
            "size_change": round(
                sum(r["chars"] for r in rows.values()) / sum(r["chars"] for r in before.values())
                - 1,
                3,
            ),
            "most_chars": max(r["chars"] for r in rows.values()),
        }
        if FULL:
            option["summary"]["new_wrong"] = sorted(
                set(option["wrong"]["let_through"]) - set(base["wrong"]["let_through"])
            )
    text = json.dumps(report, ensure_ascii=False, indent=1)
    save(text)
    print(json.dumps({k: v["summary"] for k, v in report["options"].items()}, indent=1))
    assert leaks == 0
    if FULL:
        for name, option in report["options"].items():
            assert GUARDED not in option["wrong"]["let_through"], name


# Without a model


def test_every_clause_is_in_its_document_once():
    for q in passage_set.QUESTIONS:
        for clause in q.clauses:
            assert passage_set.text(q.doc).count(clause) == 1, (q.id, clause)
    assert len(passage_set.BY_ID) == len(passage_set.QUESTIONS)
    assert all(w.question in passage_set.BY_ID for w in passage_set.FALSE)


@pytest.mark.parametrize("doc", passage_set.DOCS)
def test_paragraph_cutting_keeps_paragraphs_whole(doc):
    text = passage_set.text(doc)
    cut = [p.text for p in paragraph_passages(text)]
    assert len([p for p in sentence_passages(text)]) >= 39
    assert all(len(p) <= MAX_CHARS for p in cut)
    # Nothing is lost, and nothing is repeated: every paragraph here fits in a passage.
    assert "".join("".join(cut).split()) == "".join(text.split())
    for a, b in paragraphs(text):
        assert sum(text[a:b] in p for p in cut) >= 1
    # A heading is never left at the end of a passage, away from its text.
    assert not any(is_heading(p.split("\n\n")[-1]) for p in cut)


def test_paragraph_cutting_leaves_short_documents_as_they_are():
    """So the bilingual set, and every result measured on it, stays the same."""
    for doc in rag_set.DOCS:
        assert paragraph_passages(doc.text) == sentence_passages(doc.text), doc.key


def test_a_long_paragraph_is_cut_at_sentences():
    long = " ".join(f"Sentence number {n} says something about the matter." for n in range(40))
    cut = [p.text for p in paragraph_passages(f"RULES\n\nShort one.\n\n{long}\n\nLast one.")]
    assert cut[0] == "RULES\n\nShort one." and cut[-1] == "Last one."
    assert len(cut) > 4 and all(len(p) <= MAX_CHARS and p.endswith(".") for p in cut)


def test_lines_are_paragraphs_when_there_are_no_blank_lines():
    lines = [f"Rule {n} " + "x" * 200 + "." for n in range(6)]
    cut = [p.text for p in paragraph_passages("\n".join(lines))]
    assert cut == ["\n".join(lines[0:3]), "\n".join(lines[3:6])]


@pytest.mark.parametrize(
    "paragraph, expected",
    [
        ("## الإيجار والدفعات", True),
        ("FUEL, OIL AND CLEANING", True),
        ("=======\n2. DEFINITIONS\n=======", True),
        ("Red diesel is not supplied.", False),
        ("The director must approve:", False),
        ("هل يسمح بذلك؟", False),
        ("One line\nand another", False),
    ],
)
def test_headings(paragraph, expected):
    assert is_heading(paragraph) is expected


LIMITS = GroundingThresholds(0.45, 0.45, 0.67, 0.45, 0.45, 0.8)


def found(key: str, ordinal: int, score: float, dense: float = 0.6, **more) -> Found:
    values = {"version": "v", "page": 1, "starts_in": "A", "ends_in": "A", "flagged": False}
    return Found(
        key=key, ordinal=ordinal, text=key, score=score, dense=dense, coverage=0.0, **values | more
    )


def names(given: list[Found]) -> str:
    return "".join(p.key for p in given)


def test_the_gate_adds_only_what_is_close_to_the_best():
    ranked = [found(k, n * 5, 0.80 - n / 100) for n, k in enumerate("abcdefghijkl")]
    assert names(fixed(6)(ranked, LIMITS)) == "abcdef"
    assert names(gated(10, 0.07)(ranked, LIMITS)) == "abcdefgh"
    assert names(gated(10, 0.5)(ranked, LIMITS)) == "abcdefghij"


@pytest.mark.parametrize(
    "seed, near, expected",
    [
        ({"cut_end": True}, {}, "abcdefn"),
        # The best passage ends with a whole paragraph: nothing is missing.
        ({}, {}, "abcdef"),
        ({"cut_end": True}, {"starts_in": "B"}, "abcdef"),
        ({"cut_end": True}, {"version": "other"}, "abcdef"),
        ({"cut_end": True}, {"page": 2}, "abcdef"),
        ({"cut_end": True}, {"flagged": True}, "abcdef"),
        ({"cut_end": True}, {"dense": 0.30}, "abcdef"),
    ],
)
def test_a_neighbour_must_continue_the_passage_and_pass_every_check(seed, near, expected):
    ranked = [found("a", 0, 0.9, **seed)]
    ranked += [found(k, n * 10, 0.8) for n, k in enumerate("bcdef", start=1)]
    ranked += [found("n", 1, 0.5, **near)]
    assert names(neighbours(1)(ranked, LIMITS)) == expected


def test_a_neighbour_is_never_given_twice_and_the_total_is_capped():
    ranked = [found(k, n, 0.9 - n / 100, cut_end=True, cut_start=True) for n, k in enumerate("abc")]
    ranked += [found(k, n * 10, 0.5, cut_end=True) for n, k in enumerate("def", start=1)]
    ranked += [found("x", 3, 0.4), found("y", 11, 0.4), found("z", 21, 0.4)]
    # b continues a and is there already; x continues c.
    assert names(neighbours(3)(ranked, LIMITS)) == "abcdefx"
    assert names(neighbours(6)(ranked, LIMITS)) == "abcdefxy"


def test_where_a_passage_lies():
    page = "FIRST\n\nOne. Two. Three.\n\nSECOND\n\nFour."
    middle = place(page, "Two.")
    assert middle == {"starts_in": "FIRST", "ends_in": "FIRST", "cut_start": True, "cut_end": True}
    across = place(page, "Three.\n\nSECOND\n\nFour.")
    assert (across["starts_in"], across["ends_in"]) == ("FIRST", "SECOND")
    assert (across["cut_start"], across["cut_end"]) == (True, False)
