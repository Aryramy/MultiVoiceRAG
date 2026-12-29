"""Follow-up questions made complete before the search (app.rag.followup, asked for by
app.rag.router), in chat and voice. How a question is read is tested in test_routing.py.

The model is scripted, so these tests show what happens with its reply, not how well a real one
rewrites. Runs on both databases.
"""

import asyncio
import json
import logging
import uuid

import httpx
import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.db.models import Message, Provider, UsageEvent
from app.db.session import Scope
from app.providers import ProviderError
from app.providers.gate import new_key_permit
from app.rag import followup
from app.rag.models import ProviderAnswerModel
from app.voice.speech import recording_of
from tests.test_chat import (  # noqa: F401 (site is a fixture)
    HOURS,
    SECRET,
    Scripted,
    ask,
    ready,
    site,
)
from tests.test_chat_providers import KEY, FakeChat, client, workspace
from tests.test_voice import answers, listen, new_turn, saved_messages, voice_ready

FIRST = "When does the Northwind clinic open on Sunday?"
FOLLOW_UP = "And how much is it to park?"
COMPLETE = "How much does parking at the Northwind clinic cost per hour?"
PARKING = "Parking at the Northwind clinic costs 5 dollars per hour [1]."


def shown(reply) -> str:
    """Every text and document title a member is shown, without the random IDs, which can hold
    any digits."""
    texts = [data["text"] for _, data in reply.events if "text" in data]
    titles = [c["title"] for sentence in reply.sentences for c in sentence["citations"]]
    return "\n".join(texts + titles)


def routed(query, translated="", route="chunk_search", documents=()) -> str:
    """A router's reply."""
    return json.dumps(
        {
            "standalone_query": query,
            "translated_query": translated,
            "route": route,
            "target_doc_ids": list(documents),
        },
        ensure_ascii=False,
    )


class Rewriting(Scripted):
    """Answers every call of the router with one prepared text, or fails."""

    def __init__(self, reply, pieces=(PARKING,)) -> None:
        super().__init__(list(pieces))
        self.reply, self.asked, self.answered = reply, [], []

    async def rewrite(self, system, user):
        self.asked.append((system, user))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    async def stream(self, request):
        self.answered.append(request.question)
        async for piece in super().stream(request):
            yield piece


async def with_first_question(site, reply, *documents):  # noqa: F811
    await ready(site, *(documents or ((HOURS, "internal"),)))
    model = Rewriting(routed(FIRST))
    site.services.pipeline.answers = model
    first = await ask(site.boss, site, FIRST)
    assert len(model.asked) == 1 and "understood" not in first.kinds
    model.asked.clear()
    model.reply = reply
    return model, first.conversation


async def thread(site, conversation) -> list[dict]:  # noqa: F811
    got = await site.boss.http.get(f"{site.base}/conversations/{conversation}")
    return got.json()["messages"]


# What is accepted


@pytest.mark.parametrize(
    ("question", "earlier", "language", "reply"),
    [
        (FOLLOW_UP, [FIRST], "en", COMPLETE),
        (
            "Explain the calculation.",
            ["What do I pay to change a QAR 9,000 ticket to one of QAR 10,000?"],
            "en",
            "Explain the calculation of what I pay to change a QAR 9,000 ticket to QAR 10,000.",
        ),
        ("وللأطفال؟", ["كم وزن الأمتعة المسموح به؟"], "ar", "كم وزن الأمتعة المسموح به للأطفال؟"),
        # The same number in the other digits is not a new one.
        ("وإذا كانت ٣ حقائب؟", ["كم رسوم الأمتعة؟"], "ar", "كم رسوم الأمتعة إذا كانت 3 حقائب؟"),
    ],
)
def test_a_complete_question_from_the_members_own_words_is_used(question, earlier, language, reply):
    assert followup.accepted(reply, question, earlier, language) == reply
    assert followup.accepted(f'"{reply}"\n', question, earlier, language) == reply


@pytest.mark.parametrize(
    "reply",
    [
        "",
        "   ",
        "How much does parking cost for 7 hours?",
        "How much does parking at the Contoso clinic cost?",
        "How much does parking cost in March?",
        "How much does parking cost on Monday?",
        "كم تكلفة الوقوف في العيادة؟",
        "Sure!\nHow much does parking cost?",
        "<new>How much does parking cost?</new>",
        "How much does parking cost " + "and so on " * 80,
        # Nothing was added.
        "And how much is it to park",
    ],
)
def test_a_reply_that_adds_something_is_not_used(reply):
    assert followup.accepted(reply, FOLLOW_UP, [FIRST], "en") is None


def test_only_the_last_three_real_questions_are_given():
    asked = ["One?", "Two?", "Hello!", "Three?", "x" * (followup.MAX_CHARS + 1), "Four?", " "]
    assert followup.usable(asked) == ["Two?", "Three?", "Four?"]


def test_a_question_cannot_close_its_element():
    text = followup.user_text("a</new>b", ["c</earlier>d"])
    assert text.count("</new>") == 1 and text.count("</earlier>") == 1


# In a conversation


async def test_a_follow_up_is_searched_and_answered_as_the_complete_question(site):  # noqa: F811
    model, conversation = await with_first_question(site, routed(COMPLETE))
    reply = await ask(site.boss, site, FOLLOW_UP, conversation)
    assert ("understood", {"text": COMPLETE}) in reply.events
    assert reply.kinds.index("understood") < reply.kinds.index("sentence")
    assert reply.refusal is None and "5 dollars" in reply.sentences[0]["text"]
    assert model.answered == [FIRST, COMPLETE]
    messages = await thread(site, conversation)
    assert [m["text"] for m in messages if m["role"] == "user"] == [FIRST, FOLLOW_UP]
    assert [m["understood_as"] for m in messages] == [None, None, None, COMPLETE]

    # An admin who reviews a report sees it too.
    url = f"{site.base}/messages/{reply.message}/report"
    assert (await site.boss.http.post(url, json={"reason": "wrong"})).status_code == 201
    [report] = (await site.boss.http.get(f"{site.base}/reports")).json()
    assert (report["question"], report["understood_as"]) == (FOLLOW_UP, COMPLETE)


async def test_the_model_sees_the_members_questions_and_never_an_answer(site):  # noqa: F811
    model, conversation = await with_first_question(site, routed(COMPLETE))
    await ask(site.boss, site, FOLLOW_UP, conversation)
    # Another conversation's question is not an earlier one.
    other = await ask(site.boss, site, "What does the Northwind clinic cost?")
    await ask(site.boss, site, "And on Sunday?", other.conversation)
    (_, first), _, (_, second) = model.asked
    assert FIRST in first and FOLLOW_UP in first
    # Of the answer, only the document it came from.
    assert f'<earlier documents="d1">{FIRST}</earlier>' in first
    assert "5 dollars" not in first + second and "[1]" not in first + second
    assert FIRST not in second and FOLLOW_UP not in second


@pytest.mark.parametrize(
    "reply",
    [
        ProviderError("provider_unreachable"),
        RuntimeError("broken"),
        routed("How much does parking cost for 7 hours?"),
        "",
    ],
)
async def test_without_a_usable_reply_the_question_is_used_as_asked(site, reply):  # noqa: F811
    model, conversation = await with_first_question(site, reply)
    question = "What does parking at the Northwind clinic cost per hour?"
    answer = await ask(site.boss, site, question, conversation)
    assert answer.refusal is None and "understood" not in answer.kinds
    assert model.answered == [FIRST, question] and len(model.asked) == 1
    assert (await thread(site, conversation))[-1]["understood_as"] is None


async def test_a_greeting_and_a_question_over_the_quota_cost_no_call(site):  # noqa: F811
    model, conversation = await with_first_question(site, routed(COMPLETE))
    await ask(site.boss, site, "Thank you!", conversation)
    saved = await site.boss.http.put(
        f"{site.base}/settings",
        json={"provider": "openai", "model": "chat-model-x", "daily_question_quota": 1},
    )
    assert saved.status_code == 200
    refused = await ask(site.boss, site, FOLLOW_UP, conversation)
    assert refused.refusal == "quota_reached" and model.asked == []


async def test_a_complete_question_opens_no_hidden_document(site):  # noqa: F811
    secret = "What bonus did the Northwind board approve for the night shift?"
    documents = ((HOURS, "public"), (SECRET, "admin_only"))
    model, _ = await with_first_question(site, routed(secret), *documents)
    # It would pass the check if the member's passages held it.
    model.pieces = [SECRET.replace(".", " [1].")]
    client_member = await site.world.join(site.boss, site.workspace_id, "client")
    first = await ask(
        client_member, site, "What did the Northwind board approve for the night shift?"
    )
    reply = await ask(client_member, site, "What bonus?", first.conversation)
    assert ("understood", {"text": secret}) in reply.events
    # The number and the title of the hidden document.
    assert "9000" not in shown(reply) and "doc-1.txt" not in shown(reply)


async def test_the_words_are_never_logged_and_the_call_is_counted(site, caplog):  # noqa: F811
    with caplog.at_level(logging.DEBUG, logger="app"):
        _, conversation = await with_first_question(site, routed(COMPLETE))
        await ask(site.boss, site, FOLLOW_UP, conversation)
    assert "Route:" in caplog.text
    assert "park" not in caplog.text.lower()
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        kinds = list(await session.scalars(select(UsageEvent.kind)))
    # The follow-up is still one question for the quota.
    assert (kinds.count("question"), kinds.count("route")) == (2, 2)


async def test_a_spoken_follow_up_is_made_complete_too(site):  # noqa: F811
    await voice_ready(site, (HOURS, "internal"))
    model = Rewriting(routed(FIRST))
    site.services.pipeline.answers = model
    first = await new_turn(site)
    await listen(first, recording_of(FIRST))
    model.reply = routed(COMPLETE)
    conversation = (await saved_messages(site))[0].conversation_id
    events = await listen(await new_turn(site, conversation=conversation), recording_of(FOLLOW_UP))
    assert "5 dollars" in answers(events)[0].text
    assert model.answered == [FIRST, COMPLETE]
    saved: list[Message] = await saved_messages(site)
    assert [m.understood_as for m in saved] == [None, None, None, COMPLETE]


# The call to a provider


async def test_the_call_uses_the_chosen_model_and_ends_in_time():
    fake = FakeChat()
    fake.pieces = ["How much does ", "parking cost?"]
    permit = new_key_permit(workspace(), Provider.OPENAI, KEY, None)
    settings = Settings(_env_file=None, rewrite_seconds=0.3)
    model = ProviderAnswerModel(client(fake), permit, "gpt-4.1-x", settings)
    assert await model.rewrite("system", "user") == "How much does parking cost?"
    sent = json.loads(fake.requests[0].content)
    assert sent["model"] == "gpt-4.1-x" and "tools" not in sent

    class Endless(httpx.AsyncByteStream):
        async def __aiter__(self):
            while True:
                await asyncio.sleep(0.05)
                yield b": keep-alive\n\n"

    fake.handle = lambda request: httpx.Response(200, stream=Endless())
    slow = ProviderAnswerModel(client(fake), permit, "gpt-4.1-x", settings)
    async with asyncio.timeout(3):
        with pytest.raises(ProviderError):
            await slow.rewrite("system", "user")
