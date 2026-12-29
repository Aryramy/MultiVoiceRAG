"""A language model as the judge of every answer (F030): the settings, the gate, the pipeline
and the call. No provider is called. Runs on both databases."""

import asyncio
import json
import uuid

import httpx
import pytest
from sqlalchemy import select, update

from app.core.safe_http import SafeClient
from app.db.models import ChatSettings, Provider, Role, UsageEvent
from app.db.session import Scope
from app.providers import judge as calls
from app.providers.base import ProviderError
from app.providers.gate import stored_key_permit
from app.rag.grounding import SCHEMA, Result
from app.rag.judges import ProviderJudges
from app.rag.pipeline import Asker, Refused, SentenceOut
from tests.ingestion_support import change_workspace
from tests.test_chat import (
    CHAT_MODEL,
    HOURS,
    JUDGE,
    Scripted,
    Slow,
    add_key,
    ask,
    ready,
    site,  # noqa: F401 - a fixture
)

QUESTION = "When does the Northwind clinic open on Sunday?"
OPENS = "The Northwind clinic opens at 8:00 on Sunday [1]."
PARKING = "Parking at the Northwind clinic costs 5 dollars per hour [1]."


def chosen(**changes) -> dict:
    return {
        "provider": "openai",
        "model": CHAT_MODEL,
        "check_provider": "gemini",
        "check_model": JUDGE,
        "check_paid_tier_confirmed": True,
        **changes,
    }


class FakeJudge:
    """Turns down the sentences that hold a given word, or fails."""

    provider = "gemini"

    def __init__(self, bad: str = "\0", error: Exception | None = None, seconds=0.0) -> None:
        self.bad, self.error, self.seconds = bad, error, seconds
        self.asked: list[list[str]] = []
        self.contexts: list[str] = []
        self.sources: list[list[int]] = []

    async def judge(self, session_or_claims, second, context=None):
        if context is None:
            return self
        self.asked.append([c.text for c in session_or_claims])
        self.sources.append([s.number for s in second])
        self.contexts.append(context)
        await asyncio.sleep(self.seconds)
        if self.error:
            raise self.error
        return [
            Result("not_stated", "verdict") if self.bad in c.text else Result("supported", None)
            for c in session_or_claims
        ]


async def judged(site, writer, judge) -> None:  # noqa: F811
    await ready(site, (HOURS, "internal"))
    site.services.pipeline.answers = writer
    site.services.pipeline.judges = judge


# Settings


async def test_only_a_measured_model_with_a_key_can_be_chosen(site):  # noqa: F811
    async def save(**changes):
        answer = await site.boss.http.put(f"{site.base}/settings", json=chosen(**changes))
        return answer.status_code, answer.json().get("detail", {})

    await add_key(site)
    assert (await save())[0] == 409
    await add_key(site, "gemini", JUDGE)
    assert (await save(check_paid_tier_confirmed=False))[0] == 422
    assert (await save(check_model=None))[0] == 422
    status, detail = await save(check_provider="openai", check_model=CHAT_MODEL)
    assert status == 422 and "model_not_measured" in str(detail)

    assert (await save())[0] == 200
    found = (await site.boss.http.get(f"{site.base}/settings")).json()
    assert (found["check_provider"], found["check_model"]) == ("gemini", JUDGE)
    assert found["check_choices"] == [{"provider": "gemini", "models": [JUDGE]}]
    # Left out: no judge, so questions are refused.
    await site.boss.http.put(
        f"{site.base}/settings", json={"provider": "openai", "model": CHAT_MODEL}
    )
    found = (await site.boss.http.get(f"{site.base}/settings")).json()
    assert found["check_provider"] is None and not found["check_paid_tier_confirmed"]


async def test_a_strict_workspace_cannot_choose_it(site):  # noqa: F811
    await add_key(site, "compatible")
    await add_key(site, "gemini", JUDGE)
    workspace_id = uuid.UUID(site.workspace_id)
    await change_workspace(site.services.database, workspace_id, strict_local_only=True)
    answer = await site.boss.http.put(f"{site.base}/settings", json=chosen(provider="compatible"))
    assert answer.status_code == 403
    assert (await site.boss.http.get(f"{site.base}/settings")).json()["check_choices"] == []


# The pipeline


async def test_a_judged_answer_is_sent_and_recorded(site):  # noqa: F811
    judge = FakeJudge()
    await judged(site, Scripted([OPENS, " ", PARKING]), judge)
    reply = await ask(site.boss, site, QUESTION)
    assert [s["text"] for s in reply.sentences] == [OPENS, PARKING]
    assert reply.sentences[0]["citations"][0]["title"] == "doc-0.txt"
    # Both sentences in one call, without their marks, and only the cited passage.
    assert judge.asked == [[OPENS.replace(" [1]", ""), PARKING.replace(" [1]", "")]]
    assert judge.sources == [[1]]
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        kinds = (await session.scalars(select(UsageEvent.kind))).all()
    assert sorted(kinds) == ["answer", "check", "question", "route"]


async def test_the_first_sentence_turned_down_stops_the_answer(site):  # noqa: F811
    await judged(site, Scripted([OPENS, " Parking is free [1]. ", PARKING]), FakeJudge("free"))
    reply = await ask(site.boss, site, QUESTION)
    assert reply.stopped and [s["text"] for s in reply.sentences] == [OPENS]

    site.services.pipeline.judges = FakeJudge("clinic")
    reply = await ask(site.boss, site, QUESTION)
    assert reply.refusal == "answer_unconfirmed" and reply.sentences == []


@pytest.mark.parametrize("second", ["Parking is cheap.", "Parking is cheap [9]."])
async def test_a_missing_or_unknown_citation_stops_without_asking(site, second):  # noqa: F811
    judge = FakeJudge()
    await judged(site, Scripted([OPENS, " ", second, " ", PARKING]), judge)
    reply = await ask(site.boss, site, QUESTION)
    assert reply.stopped and len(reply.sentences) == 1
    assert judge.asked == [[OPENS.replace(" [1]", "")]]


async def test_a_written_answer_is_judged_whole_in_one_call(site):  # noqa: F811
    judge = FakeJudge(seconds=0.02)
    lines = [f"The Northwind clinic rule {n} holds [1]." for n in range(1, 11)]
    await judged(site, Scripted([line + " " for line in lines]), judge)
    reply = await ask(site.boss, site, QUESTION)
    assert [s["text"] for s in reply.sentences] == lines[:8]
    assert [len(group) for group in judge.asked] == [8] and judge.contexts == [""]


@pytest.mark.parametrize("error", [ProviderError("provider_unreachable"), RuntimeError("broke")])
async def test_a_judge_that_fails_stops_the_answer(site, error):  # noqa: F811
    """Never unchecked."""
    await judged(site, Scripted([OPENS]), FakeJudge(error=error))
    reply = await ask(site.boss, site, QUESTION)
    assert reply.refusal == "check_unavailable" and reply.sentences == []


async def test_what_was_written_before_a_failure_is_judged_and_sent(site):  # noqa: F811
    writer = Scripted([OPENS + " Parking", " costs"], fail_after=1)
    await judged(site, writer, FakeJudge())
    reply = await ask(site.boss, site, QUESTION)
    assert reply.stopped and [s["text"] for s in reply.sentences] == [OPENS]


async def test_no_answer_and_an_empty_answer_are_refused_without_the_judge(site):  # noqa: F811
    judge = FakeJudge()
    await judged(site, Scripted(["NO_ANSWER"]), judge)
    assert (await ask(site.boss, site, QUESTION)).refusal == "no_evidence"
    site.services.pipeline.answers = Scripted([])
    assert (await ask(site.boss, site, QUESTION)).refusal == "answer_unconfirmed"
    assert judge.asked == []


async def test_strict_mode_set_later_blocks_a_saved_judge(site):  # noqa: F811
    writer, judge = Scripted([OPENS]), FakeJudge()
    await judged(site, writer, judge)
    await add_key(site, "compatible")
    workspace_id = uuid.UUID(site.workspace_id)
    async with site.services.database.session(Scope(workspace_id)) as session:
        await session.execute(update(ChatSettings).values(provider="compatible"))
        await session.commit()
    await change_workspace(site.services.database, workspace_id, strict_local_only=True)
    reply = await ask(site.boss, site, QUESTION)
    assert reply.refusal == "check_not_allowed"
    assert writer.calls == 0 and judge.asked == []


async def test_the_first_spoken_sentence_is_judged_by_itself(site):  # noqa: F811
    """So it can be said while the rest is written and judged."""
    judge = FakeJudge()
    lines = [f"The Northwind clinic rule {n} holds [1]." for n in range(1, 11)]
    await judged(site, Scripted([line + " " for line in lines]), judge)
    asker = Asker(uuid.UUID(site.workspace_id), uuid.uuid4(), Role.ADMIN, source="voice")
    events = [e async for e in site.services.pipeline.answer(asker, QUESTION)]
    assert [e.text for e in events if isinstance(e, SentenceOut)] == lines[:8]
    assert [len(group) for group in judge.asked] == [1, 4, 3]
    assert judge.contexts[0] == "" and "rule 1" in judge.contexts[1]


@pytest.mark.parametrize(
    ("judge", "refusal"),
    [
        (FakeJudge("clinic"), "answer_unconfirmed"),
        (FakeJudge(error=RuntimeError("broke")), "check_unavailable"),
    ],
)
async def test_a_spoken_sentence_that_is_not_confirmed_is_never_said(site, judge, refusal):  # noqa: F811
    await judged(site, Scripted([OPENS, " ", PARKING]), judge)
    asker = Asker(uuid.UUID(site.workspace_id), uuid.uuid4(), Role.ADMIN, source="voice")
    events = [e async for e in site.services.pipeline.answer(asker, QUESTION)]
    assert not [e for e in events if isinstance(e, SentenceOut)]
    assert [e.code for e in events if isinstance(e, Refused)] == [refusal]


async def test_leaving_stops_the_writer_and_the_judge(site):  # noqa: F811
    judge = FakeJudge(seconds=60)
    writer = Slow([f"Rule {n} holds [1]. " for n in range(5)], 0.01)
    await judged(site, writer, judge)
    asker = Asker(uuid.UUID(site.workspace_id), uuid.uuid4(), Role.ADMIN)
    events = site.services.pipeline.answer(asker, QUESTION)

    async def read():
        async for _ in events:
            pass

    task = asyncio.create_task(read())
    while not judge.asked:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await events.aclose()
    names = [t.get_coro().__name__ for t in asyncio.all_tasks()]
    assert writer.closed and "_judge_group" not in names


# The call


def reply(verdict="supported", quote="opens at 8:00", finish="STOP") -> dict:
    row = {"sentence": 1, "quotes": [quote], "verdict": verdict}
    return said(json.dumps({"results": [row]}), finish)


def said(text: str, finish="STOP") -> dict:
    # A summary of the thinking comes first and is not the answer.
    parts = [{"text": "Let me look.", "thought": True}, {"text": text}]
    return {"candidates": [{"content": {"parts": parts}, "finishReason": finish}]}


NOT_THE_SCHEMA = said("{}")


class Server:
    def __init__(self, *answers) -> None:
        self.answers, self.requests = list(answers), []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        status, body = answer
        return httpx.Response(status, stream=httpx.ByteStream(json.dumps(body).encode()))

    def client(self) -> SafeClient:
        async def resolver(host, port):
            return ["142.250.1.1"]

        return SafeClient(resolver=resolver, transport=httpx.MockTransport(self.handle))


async def through_the_app(site, server, monkeypatch, settings):  # noqa: F811
    """A question with the real judge, key and gate; only the network is a stand-in."""
    monkeypatch.setattr(calls, "RETRY_SECONDS", 0)
    judges = ProviderJudges(site.services.box, server.client(), settings)
    await judged(site, Scripted([OPENS]), judges)
    return await ask(site.boss, site, QUESTION)


async def test_the_whole_way_to_gemini(site, monkeypatch, settings):  # noqa: F811
    server = Server((200, reply()))
    answer = await through_the_app(site, server, monkeypatch, settings)
    assert [s["text"] for s in answer.sentences] == [OPENS]
    [request] = server.requests
    assert request.url.path == f"/v1beta/models/{JUDGE}:generateContent"
    assert request.headers["x-goog-api-key"] == "fake-key-for-chat-tests"
    assert "key" not in str(request.url.query)
    sent = json.loads(request.content)
    config = sent["generationConfig"]
    # A token budget is refused by this model, and so is "minimal".
    assert config["thinkingConfig"] == {"thinkingLevel": "low"}
    row = config["responseSchema"]["properties"]["results"]["items"]
    assert row["propertyOrdering"] == ["sentence", "quotes", "verdict"]
    assert row["properties"]["verdict"]["enum"] == ["supported", "contradicted", "not_stated"]
    assert 'cites="1"' in sent["contents"][0]["parts"][0]["text"]


@pytest.mark.parametrize(
    ("answers", "refusal", "tries"),
    [
        # One more try helps.
        ([(503, {}), (200, reply())], None, 2),
        ([(429, {}), (200, reply())], None, 2),
        ([httpx.ConnectError("down"), (200, reply())], None, 2),
        # Only one.
        ([(503, {}), (503, {})], "check_unavailable", 2),
        # Asking again would not help.
        ([(403, {})], "check_unavailable", 1),
        ([(400, {"error": "thinking level not supported"})], "check_unavailable", 1),
        ([(200, reply(finish="MAX_TOKENS"))], "check_unavailable", 1),
        # Answers that do not prove the sentence.
        ([(200, reply("contradicted"))], "answer_unconfirmed", 1),
        ([(200, reply(quote="opens at 9:30"))], "answer_unconfirmed", 1),
        ([(200, NOT_THE_SCHEMA)], "answer_unconfirmed", 1),
    ],
)  # fmt: skip
async def test_failures_of_the_call(site, monkeypatch, settings, answers, refusal, tries):  # noqa: F811
    server = Server(*answers)
    answer = await through_the_app(site, server, monkeypatch, settings)
    assert answer.refusal == refusal and len(server.requests) == tries
    assert len(answer.sentences) == (refusal is None)


async def test_the_time_limit_covers_both_tries(site):  # noqa: F811
    await add_key(site, "gemini", JUDGE)

    async def slow(request):
        await asyncio.sleep(30)

    async def resolver(host, port):
        return ["142.250.1.1"]

    client = SafeClient(resolver=resolver, transport=httpx.MockTransport(slow))
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        permit = await stored_key_permit(session, site.services.box, Provider.GEMINI)
    task = calls.JudgeTask(JUDGE, "s", "u", SCHEMA, 100, 0.1)
    with pytest.raises(ProviderError, match="provider_unreachable"):
        await asyncio.wait_for(calls.ask(client, permit, task), 5)
    with pytest.raises(ProviderError, match="check_model_not_measured"):
        await calls.ask(client, permit, calls.JudgeTask("other", "s", "u", SCHEMA, 100, 1))
