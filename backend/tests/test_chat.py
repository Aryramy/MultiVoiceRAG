"""Chat through the API: the answering pipeline, history, citations, reports and the admin's
settings. Answers come from the simulated writer, or from a scripted model that misbehaves on
purpose. No provider is called. Runs on both databases.
"""

import asyncio
import json
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update

from app.api.chat import HEARTBEAT, _answer_stream
from app.core.secrets_context import provider_key_context
from app.db.models import ChatSettings, Chunk, Conversation, Message, ProviderKey, Role, UsageEvent
from app.db.session import Scope
from app.ingestion.worker import build_worker
from app.providers.base import ProviderError
from app.rag import replies
from app.rag.pipeline import Asker
from tests.ingestion_support import change_workspace
from tests.test_document_lifecycle import process, upload

CHAT_MODEL = "chat-model-x"
JUDGE = "gemini-3.8-flash"
CHECKED = {"check_provider": "gemini", "check_model": JUDGE, "check_paid_tier_confirmed": True}
HOURS = (
    "The Northwind clinic opens at 8:00 on Sunday. "
    "Parking at the Northwind clinic costs 5 dollars per hour."
)
SECRET = "The Northwind board approved a bonus of 9000 dollars for the night shift."
ARABIC_HOURS = "تفتح عيادة الواحة أبوابها في الساعة التاسعة صباحا يوم السبت."


@pytest.fixture
async def site(world, app, settings):
    operator = await world.operator()
    workspace_id, boss = await world.workspace(operator)
    services = app.state.services
    worker = build_worker(
        settings,
        services.database,
        services.files,
        services.vectors,
        box=services.box,
        embedder=services.embedder,
    )
    return SimpleNamespace(
        world=world,
        operator=operator,
        workspace_id=workspace_id,
        boss=boss,
        services=services,
        worker=worker,
        base=f"/api/workspaces/{workspace_id}/chat",
    )


async def add_key(site, provider="openai", model=CHAT_MODEL) -> None:
    """A saved key whose model writes text, as the key screen would leave it."""
    workspace_id = uuid.UUID(site.workspace_id)
    async with site.services.database.session(Scope(workspace_id)) as session:
        key_id = uuid.uuid4()
        session.add(
            ProviderKey(
                id=key_id,
                provider=provider,
                secret=site.services.box.encrypt(
                    "fake-key-for-chat-tests", provider_key_context(workspace_id, key_id)
                ),
                key_version=site.services.box.version,
                hint="",
                models=[{"id": model, "capabilities": ["llm"]}],
                voices=[],
            )
        )
        await session.commit()


async def ready(site, *documents: tuple[str, str]) -> None:
    """A chosen answer model, a chosen judge and these documents, searchable. The simulated judge
    passes a sentence that its passage holds word for word."""
    await add_key(site)
    await add_key(site, "gemini", JUDGE)
    chosen = await site.boss.http.put(
        f"{site.base}/settings", json={"provider": "openai", "model": CHAT_MODEL, **CHECKED}
    )
    assert chosen.status_code == 200, chosen.text
    for index, (text, visibility) in enumerate(documents):
        await upload(site.boss, site.workspace_id, f"doc-{index}.txt", text.encode(), visibility)
    await process(site)


def read_events(body: str) -> list[tuple[str, dict]]:
    found = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        found.append((lines["event"], json.loads(lines["data"])))
    return found


async def ask(person, site, question, conversation_id=None, language="en"):
    answer = await person.http.post(
        f"{site.base}/messages",
        json={"question": question, "conversation_id": conversation_id, "language": language},
    )
    assert answer.status_code == 200, answer.text
    assert answer.headers["content-type"].startswith("text/event-stream")
    events = read_events(answer.text)
    kinds = [kind for kind, _ in events]
    assert kinds[0] == "conversation" and kinds[-1] == "done", kinds
    return SimpleNamespace(
        events=events,
        kinds=kinds,
        conversation=events[0][1]["id"],
        message=events[-1][1]["message_id"],
        sentences=[data for kind, data in events if kind == "sentence"],
        refusal=next((data["code"] for kind, data in events if kind == "refusal"), None),
        stopped="stopped" in kinds,
    )


class Scripted:
    """A model that writes exactly what it is told, misbehaving on purpose."""

    provider = "openai"

    def __init__(self, pieces, fail_after: int | None = None) -> None:
        self.pieces, self.fail_after, self.calls = pieces, fail_after, 0

    async def model(self, session, chosen):
        return self

    async def stream(self, request):
        self.calls += 1
        for index, piece in enumerate(self.pieces):
            if self.fail_after is not None and index == self.fail_after:
                raise ProviderError("provider_unreachable")
            yield piece


# Before any model is asked


async def test_no_model_chosen_means_a_refusal_in_the_questions_language(site):
    reply = await ask(site.boss, site, "متى تفتح العيادة؟")
    assert reply.refusal == "no_answer_model"
    assert ("started", {"language": "ar"}) in reply.events
    conversation = await site.boss.http.get(f"{site.base}/conversations/{reply.conversation}")
    messages = conversation.json()["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["refusal"] == "no_answer_model"
    assert "\u0627" in messages[1]["text"]


async def test_greetings_get_a_fixed_reply_without_search_or_model(site):
    for greeting, language in (("Hello!", "en"), ("شكرا جزيلا", "ar")):
        reply = await ask(site.boss, site, greeting)
        assert reply.refusal is None
        assert len(reply.sentences) == 1 and reply.sentences[0]["citations"] == []
        assert ("started", {"language": language}) in reply.events
    # A question that starts with a greeting goes through the whole pipeline.
    reply = await ask(site.boss, site, "Hello, when does the clinic open?")
    assert reply.refusal == "no_answer_model"


async def test_a_question_without_evidence_is_refused_before_the_model(site):
    await ready(site, (HOURS, "internal"))
    scripted = Scripted(["Implants cost 300 dollars [1]."])
    site.services.pipeline.answers = scripted
    reply = await ask(site.boss, site, "How much does a dental implant cost in Paris?")
    assert reply.refusal == "no_evidence"
    assert scripted.calls == 0


async def test_too_long_a_question_is_refused(site):
    reply = await ask(site.boss, site, "word " * 500)
    assert reply.refusal == "question_too_long"


# Answers


async def test_an_answer_cites_its_passage_and_the_citation_opens(site):
    await ready(site, (HOURS, "internal"))
    reply = await ask(site.boss, site, "When does the Northwind clinic open on Sunday?")
    assert reply.refusal is None and not reply.stopped
    assert reply.sentences, reply.events
    first = reply.sentences[0]
    assert "8:00" in first["text"] and "[1]" in first["text"]
    assert first["citations"][0]["title"] == "doc-0.txt"

    thread = (await site.boss.http.get(f"{site.base}/conversations/{reply.conversation}")).json()
    answer = thread["messages"][-1]
    assert answer["citations"][0]["available"] is True
    opened = await site.boss.http.get(f"{site.base}/citations/{answer['citations'][0]['id']}")
    assert opened.status_code == 200
    assert "8:00" in opened.json()["passage"]
    assert opened.json()["current"] is True

    listed = (await site.boss.http.get(f"{site.base}/conversations")).json()
    assert listed[0]["id"] == reply.conversation
    assert listed[0]["title"].startswith("When does")


async def test_a_follow_up_joins_the_same_conversation(site):
    await ready(site, (HOURS, "internal"))
    first = await ask(site.boss, site, "When does the Northwind clinic open on Sunday?")
    second = await ask(
        site.boss, site, "How much does parking at the Northwind clinic cost?", first.conversation
    )
    assert second.conversation == first.conversation
    thread = (await site.boss.http.get(f"{site.base}/conversations/{first.conversation}")).json()
    assert [m["role"] for m in thread["messages"]] == ["user", "assistant"] * 2


async def test_arabic_question_on_an_arabic_document(site):
    await ready(site, (ARABIC_HOURS, "internal"))
    reply = await ask(site.boss, site, "متى تفتح عيادة الواحة يوم السبت؟")
    assert reply.refusal is None, reply.events
    assert "[1]" in reply.sentences[0]["text"]


async def test_members_only_find_what_their_role_may_open(site):
    await ready(site, (HOURS, "public"), (SECRET, "admin_only"))
    client = await site.world.join(site.boss, site.workspace_id, "client")
    question = "What bonus did the Northwind board approve for the night shift?"
    theirs = await ask(client, site, question)
    assert all("9000" not in s["text"] for s in theirs.sentences)
    assert {c["title"] for s in theirs.sentences for c in s["citations"]} <= {"doc-0.txt"}
    reply = await ask(site.boss, site, question)
    assert reply.refusal is None and "9000" in reply.sentences[0]["text"]


# The sentence check, with a model that misbehaves


# Voice runs the same cases (test_voice.py).
BAD_FIRST_SENTENCES = [
    # An invented number.
    (["The clinic opens at 7:00 on Sunday [1]."], "answer_unconfirmed"),
    # No citation.
    (["The clinic opens at 8:00 on Sunday."], "answer_unconfirmed"),
    # A passage that was not given.
    (["The clinic opens at 8:00 on Sunday [4]."], "answer_unconfirmed"),
    # An invented name.
    (["The Lakeside clinic opens at 8:00 on Sunday [1]."], "answer_unconfirmed"),
    # Another weekday.
    (["The Northwind clinic opens at 8:00 on Monday [1]."], "answer_unconfirmed"),
    # The model says the passages do not answer.
    (["NO_ANSWER"], "no_evidence"),
    # Nothing at all.
    ([], "answer_unconfirmed"),
]


@pytest.mark.parametrize(("pieces", "refusal"), BAD_FIRST_SENTENCES)
async def test_a_first_sentence_that_fails_refuses_and_is_never_sent(site, pieces, refusal):
    await ready(site, (HOURS, "internal"))
    site.services.pipeline.answers = Scripted(pieces)
    reply = await ask(site.boss, site, "When does the Northwind clinic open on Sunday?")
    assert reply.refusal == refusal
    assert reply.sentences == []
    thread = (await site.boss.http.get(f"{site.base}/conversations/{reply.conversation}")).json()
    assert all("7:00" not in m["text"] for m in thread["messages"])


async def test_a_later_sentence_that_fails_stops_the_answer_after_what_passed(site):
    await ready(site, (HOURS, "internal"))
    site.services.pipeline.answers = Scripted(
        [
            "The Northwind clinic opens at 8:00 ",
            "on Sunday [1]. Parking is free on ",
            "Fridays [1]. Parking costs 5 dollars per hour [1].",
        ]
    )
    reply = await ask(site.boss, site, "When does the Northwind clinic open on Sunday?")
    assert reply.stopped and reply.refusal is None
    assert [s["text"] for s in reply.sentences] == [
        "The Northwind clinic opens at 8:00 on Sunday [1]."
    ]
    thread = (await site.boss.http.get(f"{site.base}/conversations/{reply.conversation}")).json()
    saved = thread["messages"][-1]
    assert saved["stopped"] is True
    assert "free" not in saved["text"] and "5 dollars" not in saved["text"]


async def choose(site, **values) -> None:
    """Settings as they may have been saved before a rule changed."""
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        await session.execute(update(ChatSettings).values(**values))
        await session.commit()


@pytest.mark.parametrize(
    ("question", "language"),
    [("When does the Northwind clinic open on Sunday?", "en"), ("متى تفتح العيادة؟", "ar")],
)
async def test_without_a_model_that_checks_nothing_is_answered(site, question, language):
    await ready(site, (HOURS, "internal"))
    await choose(site, check_provider=None, check_model=None)
    writer = site.services.pipeline.answers = Scripted([HOURS])
    reply = await ask(site.boss, site, question)
    assert reply.refusal == "no_check_model" and writer.calls == 0
    said = next(data["text"] for kind, data in reply.events if kind == "refusal")
    assert said == replies.REFUSALS["no_check_model"][language]


async def test_a_strict_workspace_is_refused_while_no_local_model_can_check(site):
    """Never a model elsewhere, and never an unchecked answer."""
    await ready(site, (HOURS, "internal"))
    await add_key(site, "compatible")
    await choose(site, provider="compatible", check_provider=None, check_model=None)
    await change_workspace(
        site.services.database, uuid.UUID(site.workspace_id), strict_local_only=True
    )
    writer = site.services.pipeline.answers = Scripted([HOURS])
    reply = await ask(site.boss, site, "When does the Northwind clinic open on Sunday?")
    assert reply.refusal == "no_local_check" and writer.calls == 0
    assert (await site.boss.http.get(f"{site.base}/settings")).json()["check_choices"] == []


async def test_a_provider_failure_mid_answer_keeps_what_was_sent(site):
    await ready(site, (HOURS, "internal"))
    site.services.pipeline.answers = Scripted(
        ["The Northwind clinic opens at 8:00 on Sunday [1]. Parking", " costs"], fail_after=1
    )
    reply = await ask(site.boss, site, "When does the Northwind clinic open on Sunday?")
    assert reply.stopped and len(reply.sentences) == 1

    site.services.pipeline.answers = Scripted(["The Northwind"], fail_after=0)
    reply = await ask(site.boss, site, "When does the Northwind clinic open on Sunday?")
    assert reply.refusal == "generation_failed"


async def test_a_provider_that_refuses_is_explained(site):
    """Each reason has a text that says who can put it right. Others stay a general failure."""

    class Refused(Scripted):
        async def stream(self, request):
            raise ProviderError(self.pieces)
            yield

    await ready(site, (HOURS, "internal"))
    texts = set()
    for code in sorted(replies.PROVIDER_CODES):
        site.services.pipeline.answers = Refused(code)
        for language, question in (
            ("en", "When does the Northwind clinic open on Sunday?"),
            ("ar", "متى تفتح عيادة Northwind يوم الأحد؟"),
        ):
            reply = await ask(site.boss, site, question)
            said = next(data["text"] for kind, data in reply.events if kind == "refusal")
            if reply.refusal != "no_evidence":
                assert (reply.refusal, said) == (code, replies.REFUSALS[code][language])
                texts.add(said)
    assert len(texts) >= len(replies.PROVIDER_CODES)
    site.services.pipeline.answers = Refused("key_rejected")
    reply = await ask(site.boss, site, "When does the Northwind clinic open on Sunday?")
    assert reply.refusal == "generation_failed"


async def test_a_closed_stream_still_saves_what_was_sent(site):
    """The browser goes away after the first sentence."""
    await ready(site, (HOURS, "internal"))
    reply = await ask(site.boss, site, "When does the Northwind clinic open on Sunday?")
    workspace_id = uuid.UUID(site.workspace_id)
    async with site.services.database.session(Scope(workspace_id)) as session:
        before = len((await session.scalars(select(Message))).all())
        owner = await session.scalar(select(Conversation.user_id))
    asker = Asker(workspace_id, owner, Role.ADMIN)
    stream = _answer_stream(
        site.services,
        asker,
        uuid.UUID(reply.conversation),
        "When does the Northwind clinic open on Sunday?",
    )
    async for chunk in stream:
        if chunk.startswith("event: sentence"):
            break
    await stream.aclose()
    async with site.services.database.session(Scope(workspace_id)) as session:
        after = (await session.scalars(select(Message).order_by(Message.created_at))).all()
    assert len(after) == before + 1
    assert "8:00" in after[-1].text and after[-1].role == "assistant"


class Slow(Scripted):
    """A model that is silent for a while first, as a self-hosted one is while it loads."""

    def __init__(self, pieces, seconds: float) -> None:
        super().__init__(pieces)
        self.seconds, self.closed = seconds, False

    async def stream(self, request):
        try:
            await asyncio.sleep(self.seconds)
            for piece in self.pieces:
                yield piece
        finally:
            self.closed = True


async def test_a_slow_model_keeps_the_connection_alive(site, monkeypatch):
    """Without this, the frontend's proxy cut the answer after 30 silent seconds."""
    monkeypatch.setattr("app.api.chat.HEARTBEAT_SECONDS", 0.05)
    await ready(site, (HOURS, "internal"))
    site.services.pipeline.answers = Slow(
        ["The Northwind clinic opens at 8:00 on Sunday [1]."], 0.5
    )
    answer = await site.boss.http.post(
        f"{site.base}/messages",
        json={"question": "When does the Northwind clinic open on Sunday?", "language": "en"},
    )
    blocks = answer.text.strip().split("\n\n")
    assert blocks.count(HEARTBEAT.strip()) >= 2
    events = read_events("\n\n".join(b for b in blocks if b != HEARTBEAT.strip()))
    assert [kind for kind, _ in events] == ["conversation", "started", "sentence", "done"]


async def test_leaving_while_the_model_is_silent_stops_it(site, monkeypatch):
    await ready(site, (HOURS, "internal"))
    reply = await ask(site.boss, site, "When does the Northwind clinic open on Sunday?")
    monkeypatch.setattr("app.api.chat.HEARTBEAT_SECONDS", 0.05)
    workspace_id = uuid.UUID(site.workspace_id)
    async with site.services.database.session(Scope(workspace_id)) as session:
        owner = await session.scalar(select(Conversation.user_id))
    model = site.services.pipeline.answers = Slow(["Never sent [1]."], 60)
    stream = _answer_stream(
        site.services,
        Asker(workspace_id, owner, Role.ADMIN),
        uuid.UUID(reply.conversation),
        "When does the Northwind clinic open on Sunday?",
    )
    waits = 0
    async for chunk in stream:
        waits += chunk == HEARTBEAT
        # Several, so the search is over and the model has been asked.
        if waits >= 10:
            break
    await stream.aclose()
    assert model.closed


# Rules and quotas


async def test_strict_local_only_refuses_outside_models(site):
    await ready(site, (HOURS, "internal"))
    await change_workspace(
        site.services.database, uuid.UUID(site.workspace_id), strict_local_only=True
    )
    reply = await ask(site.boss, site, "When does the Northwind clinic open on Sunday?")
    assert reply.refusal == "model_not_allowed"
    saved = await site.boss.http.put(
        f"{site.base}/settings", json={"provider": "openai", "model": CHAT_MODEL}
    )
    assert (saved.status_code, saved.json()["detail"]) == (403, "strict_local_only")
    assert (await site.boss.http.get(f"{site.base}/settings")).json()["choices"] == []


async def test_gemini_needs_the_paid_tier_confirmed(site):
    await add_key(site, provider="gemini", model="gemini-3-flash")
    body = {"provider": "gemini", "model": "gemini-3-flash"}
    refused = await site.boss.http.put(f"{site.base}/settings", json=body)
    assert (refused.status_code, refused.json()["detail"]) == (422, "gemini_paid_tier_required")
    saved = await site.boss.http.put(
        f"{site.base}/settings", json={**body, "paid_tier_confirmed": True}
    )
    assert saved.status_code == 200 and saved.json()["paid_tier_confirmed"] is True


async def test_settings_need_a_saved_key_and_a_language_model(site):
    body = {"provider": "openai", "model": CHAT_MODEL}
    missing = await site.boss.http.put(f"{site.base}/settings", json=body)
    assert (missing.status_code, missing.json()["detail"]) == (409, "no_key")
    await add_key(site)
    wrong = await site.boss.http.put(f"{site.base}/settings", json={**body, "model": "other"})
    assert (wrong.status_code, wrong.json()["detail"]) == (422, "model_not_a_language_model")
    half = await site.boss.http.put(f"{site.base}/settings", json={"provider": "openai"})
    assert half.status_code == 422


async def test_only_admins_change_chat_settings_and_quotas(site):
    staff = await site.world.join(site.boss, site.workspace_id, "staff")
    for method, path, body in (
        ("GET", "/settings", None),
        ("PUT", "/settings", {}),
        ("PUT", f"/quotas/{uuid.uuid4()}", {}),
        ("GET", "/reports", None),
    ):
        answer = await staff.http.request(method, f"{site.base}{path}", json=body)
        assert answer.status_code == 403, (method, path)


async def test_the_daily_quota_counts_every_question(site):
    await ready(site, (HOURS, "internal"))
    staff = await site.world.join(site.boss, site.workspace_id, "staff")
    members = (await site.boss.http.get(f"/api/workspaces/{site.workspace_id}/members")).json()
    theirs = next(m for m in members if m["email"] == staff.email)
    changed = await site.boss.http.put(
        f"{site.base}/quotas/{theirs['id']}", json={"daily_question_quota": 1}
    )
    assert changed.status_code == 204
    question = "When does the Northwind clinic open on Sunday?"
    assert (await ask(staff, site, question)).refusal is None
    assert (await ask(staff, site, question)).refusal == "quota_reached"
    # The admin has the workspace's default.
    assert (await ask(site.boss, site, question)).refusal is None
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        kinds = (await session.scalars(select(UsageEvent.kind))).all()
    assert kinds.count("question") == 3 and "answer" in kinds


# Privacy between members


async def test_members_see_only_their_own_conversations_and_citations(site):
    await ready(site, (HOURS, "public"))
    reply = await ask(site.boss, site, "When does the Northwind clinic open on Sunday?")
    thread = (await site.boss.http.get(f"{site.base}/conversations/{reply.conversation}")).json()
    citation = thread["messages"][-1]["citations"][0]["id"]
    client = await site.world.join(site.boss, site.workspace_id, "client")
    assert (await client.http.get(f"{site.base}/conversations")).json() == []
    for method, path in (
        ("GET", f"/conversations/{reply.conversation}"),
        ("DELETE", f"/conversations/{reply.conversation}"),
        ("GET", f"/citations/{citation}"),
    ):
        assert (await client.http.request(method, f"{site.base}{path}")).status_code == 404
    taken = await client.http.post(
        f"{site.base}/messages", json={"question": "x", "conversation_id": reply.conversation}
    )
    assert taken.status_code == 404
    report = await client.http.post(
        f"{site.base}/messages/{reply.message}/report", json={"reason": "wrong"}
    )
    assert report.status_code == 404


async def test_a_deleted_source_is_shown_as_removed(site):
    await ready(site, (HOURS, "internal"))
    reply = await ask(site.boss, site, "When does the Northwind clinic open on Sunday?")
    document = reply.sentences[0]["citations"][0]["document_id"]
    deleted = await site.boss.http.delete(
        f"/api/workspaces/{site.workspace_id}/documents/{document}"
    )
    assert deleted.status_code == 204
    await process(site)
    thread = (await site.boss.http.get(f"{site.base}/conversations/{reply.conversation}")).json()
    cited = thread["messages"][-1]["citations"][0]
    assert cited == {
        "id": None,
        "marker": 1,
        "document_id": None,
        "title": None,
        "sheet": None,
        "page_start": 1,
        "page_end": 1,
        "available": False,
    }
    # The answer's text stays until the retention period ends.
    assert "8:00" in thread["messages"][-1]["text"]


async def test_a_citation_opens_its_page_after_the_document_is_cut_again(site):
    """`app.cli reindex` replaces passages. The answer still points at the right page."""
    await ready(site, (HOURS, "internal"))
    reply = await ask(site.boss, site, "When does the Northwind clinic open on Sunday?")
    thread = (await site.boss.http.get(f"{site.base}/conversations/{reply.conversation}")).json()
    path = f"{site.base}/citations/{thread['messages'][-1]['citations'][0]['id']}"
    before = (await site.boss.http.get(path)).json()
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        await session.execute(update(Chunk).values(id=uuid.uuid4()))
        await session.commit()
    after = await site.boss.http.get(path)
    assert after.status_code == 200
    assert after.json() == before | {"passage": before["page_text"]}


async def test_deleting_a_conversation_removes_its_messages(site):
    reply = await ask(site.boss, site, "Hello")
    gone = await site.boss.http.delete(f"{site.base}/conversations/{reply.conversation}")
    assert gone.status_code == 204
    assert (await site.boss.http.get(f"{site.base}/conversations")).json() == []
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        assert (await session.scalars(select(Message))).all() == []


# Reports


async def test_reports_reach_the_admin_once(site):
    await ready(site, (HOURS, "internal"))
    staff = await site.world.join(site.boss, site.workspace_id, "staff")
    reply = await ask(staff, site, "When does the Northwind clinic open on Sunday?")
    path = f"{site.base}/messages/{reply.message}/report"
    sent = await staff.http.post(path, json={"reason": "not_supported", "note": "Check it"})
    assert sent.status_code == 201
    again = await staff.http.post(path, json={"reason": "wrong"})
    assert (again.status_code, again.json()["detail"]) == (409, "already_reported")
    reports = (await site.boss.http.get(f"{site.base}/reports")).json()
    assert [r["reason"] for r in reports] == ["not_supported"]
    assert reports[0]["question"].startswith("When does")
    # The admin may open a reported answer's citation, not the conversation.
    citation = reports[0]["citations"][0]["id"]
    assert (await site.boss.http.get(f"{site.base}/citations/{citation}")).status_code == 200
    other = f"{site.base}/conversations/{reply.conversation}"
    assert (await site.boss.http.get(other)).status_code == 404
    thread = (await staff.http.get(other)).json()
    assert thread["messages"][-1]["reported"] is True
