"""Do completed follow-up questions find the right passage? (D121)

The replies of a real model were saved once (`followup_calls`); no language model is called here.
Each conversation is searched three ways: with the question as asked, with the one the app would
use, and with the complete question a person wrote, which shows what the search itself can find.

Needs the real search model (VR_PASSAGE_RANKS=1). With VR_RAG_EVAL=1 false sentences are also
tried against the passages. Both run in GitHub Actions only.
"""

import json
import os
from pathlib import Path

import pytest

from app.db.models import Role
from app.ingestion import chunking
from app.rag import followup
from tests import passage_set, rag_set
from tests.followup_set import BY_ID, COMPLETE, FOLLOW_UP, HIDDEN, TALKS, documents
from tests.test_passage_cut import (  # noqa: F401 (site is a fixture)
    FULL,
    fill,
    given,
    let_through,
    needs_the_model,
    site,
)

REPLIES = Path(__file__).with_name("followup_replies.json")
# D121. Not to be changed to make a run pass.
SAME_LANGUAGE_FOUND = 0.90
FALSE = {w.question: w.sentence for w in passage_set.FALSE}


def used(talk, reply: str) -> str:
    """The question the app would search with."""
    earlier = followup.usable(list(talk.earlier))
    return followup.accepted(reply, talk.question, earlier, talk.language) or talk.question


def save(text: str) -> None:
    if path := os.environ.get("VR_FOLLOW_UP_OUTPUT"):
        Path(path).write_text(text, "utf-8")


@needs_the_model
@pytest.mark.skipif(not REPLIES.exists(), reason="no replies saved")
async def test_completed_questions_find_the_right_passage(site, monkeypatch):  # noqa: F811
    saved = json.loads(REPLIES.read_text("utf-8"))["replies"]
    hidden = {d.key for d in rag_set.DOCS if d.visibility == "admin_only"}
    workspace_id, where = await fill(site, monkeypatch, chunking.passages)
    rows, leaks = {}, 0
    for talk in TALKS:
        role = Role.STAFF if talk.kind == HIDDEN else Role.ADMIN
        row = {"kind": talk.kind, "language": talk.language}
        ways = {"asked": talk.question, "used": used(talk, saved[talk.id]["reply"])}
        if talk.ideal:
            ways["ideal"] = talk.ideal
        for way, question in ways.items():
            chosen = await given(site, workspace_id, question, role)
            texts = [e.hit.chunk.text for e in chosen]
            row[way] = sum(any(c in t for t in texts) for c in talk.clauses)
            if role is Role.STAFF:
                leaks += sum(where[e.hit.chunk.id] in hidden for e in chosen)
            if FULL and talk.false:
                row[f"{way}_false"] = bool(await let_through(site, FALSE[talk.false], chosen))
        rows[talk.id] = row
    report: dict = {"hidden_passages_given": leaks}
    for language in ("en", "ar"):
        asked = [r for r in rows.values() if (r["kind"], r["language"]) == (FOLLOW_UP, language)]
        report[language] = {w: sum(r[w] for r in asked) for w in ("asked", "used", "ideal")}
        report[language]["of"] = len(asked)
    report["missed"] = [i for i, r in rows.items() if r["kind"] == FOLLOW_UP and not r["used"]]
    complete = {i: r for i, r in rows.items() if r["kind"] == COMPLETE}
    report["complete"] = len(complete)
    report["complete_worse"] = [i for i, r in complete.items() if r["used"] < r["asked"]]
    if FULL:
        tried = [r for r in rows.values() if "used_false" in r]
        report["false_tried"] = len(tried)
        report["false_let_through"] = {
            way: [i for i, r in rows.items() if r.get(f"{way}_false")]
            for way in ("asked", "used", "ideal")
        }
    text = json.dumps(report, ensure_ascii=False, indent=1)
    print("\nFOLLOW-UPS", text)
    save(json.dumps(report | {"rows": rows}, indent=1))
    assert leaks == 0
    assert report["complete_worse"] == []
    for language in ("en", "ar"):
        found = report[language]
        assert found["used"] / found["of"] >= SAME_LANGUAGE_FOUND, (language, found)
    if FULL:
        passed = report["false_let_through"]
        assert len(passed["used"]) <= len(passed["ideal"])


# Without a model


def test_the_conversations_can_be_measured():
    text = documents()
    assert len(BY_ID) == len(TALKS)
    for talk in TALKS:
        assert followup.usable(list(talk.earlier)), talk.id
        assert all(text.count(c) == 1 for c in talk.clauses), talk.id
        assert not talk.false or talk.false in FALSE, talk.id
        if talk.kind == FOLLOW_UP:
            # No guard is in the way of the question a person would write.
            assert used(talk, talk.ideal) == talk.ideal, talk.id


@pytest.mark.skipif(not REPLIES.exists(), reason="no replies saved")
def test_the_saved_replies_belong_to_these_questions_and_this_prompt():
    saved = json.loads(REPLIES.read_text("utf-8"))
    assert saved["prompt"] == followup.REWRITE_VERSION
    assert set(saved["replies"]) == set(BY_ID)
