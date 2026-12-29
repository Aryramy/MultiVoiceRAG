"""Standard mode, the v1 default: the answer model's own sentences are sent, for text and voice,
with no second check. Every other step stays: rights, the evidence check, the provider gate and
quotas. The rest of the suite runs in strict mode. No provider is called. Runs on both databases.
"""

import uuid

import pytest
from sqlalchemy import select

from app.core.config import Settings, VerificationMode
from app.db.models import UsageEvent
from app.db.session import Scope
from app.rag import replies
from app.rag.prompt import system_text
from app.voice.speech import recording_of
from app.voice.turn import Failed
from tests.test_chat import (  # noqa: F401 (site is a fixture)
    ARABIC_HOURS,
    HOURS,
    SECRET,
    Scripted,
    add_key,
    ask,
    choose,
    ready,
    site,
)
from tests.test_strict_local_only import (  # noqa: F401 (looked_up is a fixture)
    LOCAL,
    NO_CHECK,
    looked_up,
    strict,
    use_real_providers,
)
from tests.test_voice import answers, listen, new_turn, saved_messages, voice_ready

QUESTION = "When does the Northwind clinic open on Sunday?"
# In other words than the passage, which the simulated judge of strict mode turns down.
OWN_WORDS = "On Sundays, doors open at 8:00 [1]."
UNCITED = "Come early."


@pytest.fixture
def settings(settings) -> Settings:
    return settings.model_copy(update={"verification_mode": VerificationMode.STANDARD})


class Remembering(Scripted):
    """Also keeps what the model was given."""

    def __init__(self, pieces) -> None:
        super().__init__(pieces)
        self.requests = []

    def stream(self, request):
        self.requests.append(request)
        return super().stream(request)


def test_standard_is_the_default_and_strict_can_be_set(tmp_path, monkeypatch):
    monkeypatch.delenv("VR_VERIFICATION_MODE", raising=False)
    assert Settings(_env_file=None, data_dir=tmp_path).verification_mode == "standard"
    monkeypatch.setenv("VR_VERIFICATION_MODE", "strict")
    assert Settings(_env_file=None, data_dir=tmp_path).verification_mode == "strict"


async def test_the_whole_answer_is_sent_without_a_model_that_checks(site):  # noqa: F811
    await ready(site, (HOURS, "internal"))
    await choose(site, **NO_CHECK)
    site.services.pipeline.answers = Scripted([OWN_WORDS, " ", UNCITED])
    reply = await ask(site.boss, site, QUESTION)
    assert reply.refusal is None and not reply.stopped
    assert [s["text"] for s in reply.sentences] == [OWN_WORDS, UNCITED]
    assert reply.sentences[0]["citations"][0]["title"] == "doc-0.txt"
    thread = (await site.boss.http.get(f"{site.base}/conversations/{reply.conversation}")).json()
    assert thread["messages"][-1]["text"] == f"{OWN_WORDS} {UNCITED}"
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        kinds = (await session.scalars(select(UsageEvent.kind))).all()
    assert sorted(kinds) == ["answer", "question", "route"]
    found = (await site.boss.http.get(f"{site.base}/settings")).json()
    assert found["verification_mode"] == "standard"


async def test_a_citation_of_a_passage_that_was_not_given_is_taken_out(site):  # noqa: F811
    await ready(site, (HOURS, "internal"))
    site.services.pipeline.answers = Scripted(["Doors open at 8:00 [1, 9]. Come early [7]."])
    reply = await ask(site.boss, site, QUESTION)
    said = " ".join(s["text"] for s in reply.sentences)
    assert "[1]" in said and "9" not in said and "7" not in said
    assert [len(s["citations"]) for s in reply.sentences] == [1, 0]


@pytest.mark.parametrize(
    ("pieces", "refusal"), [(["NO_ANSWER"], "no_evidence"), ([], "answer_unconfirmed")]
)
async def test_no_answer_and_an_empty_answer_are_still_refused(site, pieces, refusal):  # noqa: F811
    await ready(site, (HOURS, "internal"))
    site.services.pipeline.answers = Scripted(pieces)
    reply = await ask(site.boss, site, QUESTION)
    assert reply.refusal == refusal and reply.sentences == []


async def test_a_question_without_evidence_never_reaches_the_model(site):  # noqa: F811
    await ready(site, (HOURS, "internal"))
    writer = site.services.pipeline.answers = Scripted(["Implants cost 300 dollars [1]."])
    reply = await ask(site.boss, site, "How much does a dental implant cost in Paris?")
    assert reply.refusal == "no_evidence" and writer.calls == 0


@pytest.mark.parametrize(
    ("document", "question", "language"),
    [(HOURS, QUESTION, "en"), (ARABIC_HOURS, "متى تفتح عيادة الواحة يوم السبت؟", "ar")],
)
async def test_a_failure_halfway_says_the_answer_was_cut_off(site, document, question, language):  # noqa: F811
    await ready(site, (document, "internal"))
    site.services.pipeline.answers = Scripted([OWN_WORDS + " Parking", " costs"], fail_after=1)
    reply = await ask(site.boss, site, question)
    assert [s["text"] for s in reply.sentences] == [OWN_WORDS]
    said = next(data["text"] for kind, data in reply.events if kind == "stopped")
    assert said == replies.CUT_OFF[language] != replies.STOPPED[language]


async def test_a_member_and_their_model_only_get_what_the_role_may_open(site):  # noqa: F811
    await ready(site, (HOURS, "public"), (SECRET, "admin_only"))
    client = await site.world.join(site.boss, site.workspace_id, "client")
    writer = site.services.pipeline.answers = Remembering([OWN_WORDS])
    question = "What did the Northwind board approve for the night shift at the clinic?"
    for person in (client, site.boss):
        await ask(person, site, question)
    theirs, admins = (" ".join(s.text for s in r.sources) for r in writer.requests)
    assert "9000" not in theirs and "9000" in admins


async def test_a_spoken_answer_is_the_same_and_complete(site):  # noqa: F811
    await voice_ready(site, (HOURS, "internal"))
    await choose(site, **NO_CHECK)
    site.services.pipeline.answers = Scripted([OWN_WORDS, " ", UNCITED])
    events = await listen(await new_turn(site), recording_of(QUESTION))
    assert [s.text for s in answers(events)] == [OWN_WORDS, UNCITED]
    saved = (await saved_messages(site))[-1]
    assert saved.refusal is None and not saved.stopped


# A strict_local_only workspace: the gate is the same in both modes


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_a_strict_workspace_sends_nothing_outside(site, looked_up, provider):  # noqa: F811
    await ready(site, (HOURS, "internal"), (ARABIC_HOURS, "internal"))
    await choose(site, provider=provider, paid_tier_confirmed=provider == "gemini")
    await strict(site)
    use_real_providers(site)
    first = await ask(site.boss, site, QUESTION)
    again = await ask(site.boss, site, QUESTION, first.conversation)
    assert first.refusal == again.refusal == "model_not_allowed"
    assert looked_up == []


async def test_a_strict_workspace_is_not_heard_outside(site, looked_up):  # noqa: F811
    await voice_ready(site, (HOURS, "internal"))
    await strict(site)
    voices = use_real_providers(site)
    events = await listen(await new_turn(site, voices), recording_of(QUESTION))
    assert events == [Failed("strict_local_only")] and looked_up == []


async def test_a_strict_workspace_may_answer_with_its_own_server(site):  # noqa: F811
    await ready(site, (HOURS, "internal"))
    await add_key(site, "compatible", "local-model")
    await choose(site, **LOCAL, **NO_CHECK)
    await strict(site)
    site.services.pipeline.answers = Scripted([OWN_WORDS])
    reply = await ask(site.boss, site, QUESTION)
    assert reply.refusal is None and [s["text"] for s in reply.sentences] == [OWN_WORDS]


@pytest.mark.parametrize("language", ["en", "ar"])
def test_the_model_is_told_to_answer_first(language):
    assert "Answer the question directly in the first sentence" in system_text(language)
