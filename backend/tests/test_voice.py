"""Voice settings and the voice turn: the one answering pipeline with speech at each end. Nobody is
called and nothing is really spoken. Runs on both databases.
"""

import asyncio
import json
import logging
import uuid

import httpx
import pytest
from sqlalchemy import select

from app.core.safe_http import SafeClient
from app.db.models import AuditLog, Membership, Message, Role, UsageEvent
from app.db.session import Scope
from app.providers import ProviderError
from app.rag.pipeline import Asker
from app.voice import turn as turns
from app.voice.speech import ProviderVoices, SimulatedVoice, recording_of
from app.voice.turn import Audio, Done, Failed, Heard, NotHeard, Say, SayEnd, VoiceTurn
from tests.ingestion_support import change_workspace
from tests.test_chat import (  # noqa: F401 (site is a fixture)
    ARABIC_HOURS,
    BAD_FIRST_SENTENCES,
    HOURS,
    SECRET,
    Scripted,
    add_key,
    ask,
    choose,
    ready,
    site,
)
from tests.test_vision import PUBLIC

QUESTION = "When does the Northwind clinic open on Sunday?"
VOICE = {
    "stt_provider": "openrouter",
    "stt_model": "a/hear",
    "tts_provider": "openrouter",
    "tts_model": "a/speak",
    "tts_voice": "Nova",
}


def settings_url(site) -> str:  # noqa: F811
    return f"/api/workspaces/{site.workspace_id}/voice/settings"


async def add_speech_key(site, provider="openrouter", voices=("Nova",)) -> None:  # noqa: F811
    from app.db.models import ProviderKey

    await add_key(site, provider)
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        key = await session.scalar(select(ProviderKey).where(ProviderKey.provider == provider))
        name = "gemini-x" if provider == "gemini" else "a"
        hears = "gemini-x-transcribe" if provider == "gemini" else "a/hear"
        key.models = [
            {"id": "a/chat", "capabilities": ["llm"]},
            {"id": hears, "capabilities": ["stt"]},
            {"id": f"{name}/speak", "capabilities": ["tts"], "voices": list(voices)},
            {"id": f"{name}/other", "capabilities": ["tts"], "voices": ["Tara"]},
            # Its provider publishes no voices for it.
            {"id": f"{name}/open", "capabilities": ["tts"], "voices": []},
        ]
        key.voices = sorted({*voices, "Tara"})
        await session.commit()


async def voice_ready(site, *documents) -> None:  # noqa: F811
    await ready(site, *documents)
    await add_speech_key(site)
    saved = await site.boss.http.put(settings_url(site), json=VOICE)
    assert saved.status_code == 200, saved.text


async def member_id(site) -> uuid.UUID:  # noqa: F811
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        return await session.scalar(
            select(Membership.user_id).where(Membership.role == Role.ADMIN.value)
        )


async def new_turn(site, voices=None, role=Role.ADMIN, conversation=None) -> VoiceTurn:  # noqa: F811
    asker = Asker(uuid.UUID(site.workspace_id), await member_id(site), role)
    services = site.services
    return VoiceTurn(
        services.database, services.pipeline, voices or services.voices, asker, conversation
    )


async def listen(turn: VoiceTurn, pcm: bytes, on=None) -> list:
    """Plays everything as it comes. `on` may act on an event instead; True means it did."""
    events = []
    async with asyncio.timeout(20):
        async for event in turn.run(pcm):
            events.append(event)
            if on is not None and on(turn, event):
                continue
            if isinstance(event, SayEnd):
                turn.played(event.number)
    return events


def answers(events) -> list[Say]:
    return [e for e in events if isinstance(e, Say) and e.number > 0]


async def saved_messages(site) -> list[Message]:  # noqa: F811
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        return list(await session.scalars(select(Message).order_by(Message.created_at)))


class FixedVoices:
    """Hands out one prepared voice, without looking at any setting."""

    def __init__(self, voice) -> None:
        self.given = voice

    async def voice(self, session):
        return self.given


# Settings


async def test_the_admin_chooses_who_hears_and_who_speaks(site):  # noqa: F811
    empty = (await site.boss.http.get(settings_url(site))).json()
    assert empty["stt_provider"] is None and empty["choices"] == []
    missing = await site.boss.http.put(settings_url(site), json=VOICE)
    assert (missing.status_code, missing.json()["detail"]) == (409, "no_key")
    await add_speech_key(site)
    offered = (await site.boss.http.get(settings_url(site))).json()["choices"]
    assert offered == [
        {
            "provider": "openrouter",
            "stt_models": ["a/hear"],
            "tts_models": ["a/speak", "a/other", "a/open"],
            "voices": {"a/speak": ["Nova"], "a/other": ["Tara"], "a/open": []},
        }
    ]
    for change, code in (
        ({"stt_model": "a/chat"}, "model_not_for_speech"),
        ({"tts_model": "a/hear"}, "model_not_for_speech"),
        ({"tts_voice": "Other"}, "voice_not_available"),
        # A voice of another model of the same provider.
        ({"tts_voice": "Tara"}, "voice_not_available"),
        ({"tts_model": "a/other"}, "voice_not_available"),
        ({"tts_voice": None}, "invalid_input"),
        ({"tts_provider": None, "tts_model": None}, "invalid_input"),
        ({"stt_model": None}, "invalid_input"),
    ):
        wrong = await site.boss.http.put(settings_url(site), json=VOICE | change)
        assert (wrong.status_code, wrong.json()["detail"]) == (422, code)
    saved = await site.boss.http.put(settings_url(site), json=VOICE)
    assert saved.status_code == 200 and VOICE.items() <= saved.json().items()
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        assert "voice_settings.saved" in list(await session.scalars(select(AuditLog.action)))
    cleared = await site.boss.http.put(settings_url(site), json={})
    assert cleared.status_code == 200 and cleared.json()["tts_provider"] is None


async def test_a_voice_name_may_be_typed_when_the_provider_lists_none(site):  # noqa: F811
    await add_speech_key(site, "compatible", voices=())
    body = VOICE | {"stt_provider": "compatible", "tts_provider": "compatible"}
    saved = await site.boss.http.put(settings_url(site), json=body | {"tts_voice": "my-voice"})
    assert saved.status_code == 200, saved.text


async def test_a_model_without_published_voices_can_be_saved_and_used(site):  # noqa: F811
    await ready(site, (HOURS, "internal"))
    await add_speech_key(site)
    for voice in ("my-voice", None):
        body = VOICE | {"tts_model": "a/open", "tts_voice": voice}
        saved = await site.boss.http.put(settings_url(site), json=body)
        assert saved.status_code == 200 and saved.json()["tts_voice"] == voice, saved.text
    odd = VOICE | {"tts_model": "a/open", "tts_voice": "a\u0000b"}
    refused = await site.boss.http.put(settings_url(site), json=odd)
    assert (refused.status_code, refused.json()["detail"]) == (422, "voice_not_available")
    # Voice counts as set up without a name.
    events = await listen(await new_turn(site), recording_of(QUESTION))
    assert answers(events) and isinstance(events[-1], Done)


async def change_key(site, **values) -> None:  # noqa: F811
    from app.db.models import ProviderKey

    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        key = await session.scalar(select(ProviderKey).where(ProviderKey.provider == "openrouter"))
        for name, value in values.items():
            setattr(key, name, value)
        await session.commit()


async def test_a_list_saved_before_asks_for_a_new_test_and_mixes_no_voices(site):  # noqa: F811
    """Until D137 a key kept the voices of all its models in one list."""
    await voice_ready(site, (HOURS, "internal"))
    old = [
        {"id": "a/hear", "capabilities": ["stt"]},
        {"id": "a/speak", "capabilities": ["tts"]},
    ]
    await change_key(site, models=old, voices=["Nova", "Tara"])
    offered = (await site.boss.http.get(settings_url(site))).json()["choices"][0]
    assert offered["voices"] == {"a/speak": None}
    refused = await site.boss.http.put(settings_url(site), json=VOICE)
    assert (refused.status_code, refused.json()["detail"]) == (422, "voices_outdated")
    # What was saved before keeps working.
    assert answers(await listen(await new_turn(site), recording_of(QUESTION)))


async def test_a_saved_voice_the_model_does_not_have_is_named_before_anyone_speaks(
    site,  # noqa: F811
):
    await voice_ready(site)
    models = [
        {"id": "a/hear", "capabilities": ["stt"]},
        {"id": "a/speak", "capabilities": ["tts"], "voices": ["Tara"]},
    ]
    await change_key(site, models=models, voices=["Tara"])
    refused = await site.boss.http.post(
        f"/api/workspaces/{site.workspace_id}/voice/sessions", json={}
    )
    assert (refused.status_code, refused.json()["detail"]) == (409, "voice_not_supported")


async def test_openai_is_offered_for_hearing_only(site):  # noqa: F811
    await add_speech_key(site, "openai")
    offered = (await site.boss.http.get(settings_url(site))).json()["choices"][0]
    assert offered["stt_models"] and offered["tts_models"] == [] and offered["voices"] == {}
    refused = await site.boss.http.put(
        settings_url(site), json=VOICE | {"stt_provider": "openai", "tts_provider": "openai"}
    )
    assert (refused.status_code, refused.json()["detail"]) == (422, "model_not_for_speech")


async def test_gemini_speech_needs_the_paid_tier_confirmed(site):  # noqa: F811
    await add_speech_key(site, "gemini")
    body = VOICE | {
        "stt_provider": "gemini",
        "stt_model": "gemini-x-transcribe",
        "tts_provider": "gemini",
        "tts_model": "gemini-x/speak",
    }
    refused = await site.boss.http.put(settings_url(site), json=body)
    assert (refused.status_code, refused.json()["detail"]) == (422, "gemini_paid_tier_required")
    saved = await site.boss.http.put(settings_url(site), json=body | {"paid_tier_confirmed": True})
    assert saved.status_code == 200 and saved.json()["paid_tier_confirmed"] is True


async def test_only_this_workspaces_admin_reaches_voice_settings(site):  # noqa: F811
    staff = await site.world.join(site.boss, site.workspace_id, "staff")
    _, other_boss = await site.world.workspace(site.operator, "Other")
    for person, status in ((staff, 403), (other_boss, 404), (site.operator, 404)):
        assert (await person.http.get(settings_url(site))).status_code == status
        assert (await person.http.put(settings_url(site), json={})).status_code == status


# A turn


async def test_a_spoken_question_gets_the_same_answer_as_a_typed_one(site):  # noqa: F811
    await voice_ready(site, (HOURS, "internal"))
    typed = await ask(site.boss, site, QUESTION)
    turn = await new_turn(site)
    events = await listen(turn, recording_of(QUESTION))
    assert [s.text for s in answers(events)] == [s["text"] for s in typed.sentences]
    first = answers(events)[0]
    assert "[1]" in first.text and "[" not in first.spoken and "8:00" in first.spoken
    assert any(isinstance(e, Audio) and e.number == 1 for e in events)
    heard = next(e for e in events if isinstance(e, Heard))
    assert isinstance(events[-1], Done) and events[-1].message_id

    thread = await site.boss.http.get(f"{site.base}/conversations/{heard.conversation_id}")
    question, answer = thread.json()["messages"]
    assert question["text"] == QUESTION
    assert answer["text"] == first.text and answer["interrupted"] is False
    assert answer["citations"][0]["available"] is True
    assert {m.source for m in (await saved_messages(site))[-2:]} == {"voice"}

    assert set(turn.timings) >= {"transcript", "search", "first_sentence", "first_audio"}
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        kinds = list(await session.scalars(select(UsageEvent.kind)))
    assert {f"voice_{stage}" for stage in turn.timings} <= set(kinds)
    # Both questions count against the daily limit, once each.
    assert kinds.count("question") == 2


async def test_an_arabic_question_joins_its_conversation(site):  # noqa: F811
    await voice_ready(site, (ARABIC_HOURS, "internal"))
    question = "متى تفتح عيادة الواحة يوم السبت؟"
    typed = await ask(site.boss, site, question)
    turn = await new_turn(site, conversation=uuid.UUID(typed.conversation))
    events = await listen(turn, recording_of(question))
    assert answers(events) and "[" not in answers(events)[0].spoken
    messages = await saved_messages(site)
    assert len(messages) == 4 and len({m.conversation_id for m in messages}) == 1


@pytest.mark.parametrize(("pieces", "refusal"), BAD_FIRST_SENTENCES)
async def test_a_sentence_that_fails_its_check_is_never_spoken(site, pieces, refusal):  # noqa: F811
    await voice_ready(site, (HOURS, "internal"))
    site.services.pipeline.answers = Scripted(pieces)
    events = await listen(await new_turn(site), recording_of(QUESTION))
    assert len(answers(events)) == 1
    saved = (await saved_messages(site))[-1]
    assert saved.refusal == refusal and saved.text == answers(events)[0].text
    assert not any(piece in say.text for piece in pieces for say in answers(events))


async def test_a_later_sentence_that_fails_stops_the_spoken_answer(site):  # noqa: F811
    await voice_ready(site, (HOURS, "internal"))
    site.services.pipeline.answers = Scripted(
        ["The Northwind clinic opens at 8:00 on Sunday [1]. ", "Parking is free on Fridays [1]."]
    )
    events = await listen(await new_turn(site), recording_of(QUESTION))
    assert len(answers(events)) == 2 and "free" not in str(events)
    assert (await saved_messages(site))[-1].stopped is True


async def test_without_a_model_that_checks_nothing_is_spoken_but_the_reason(site):  # noqa: F811
    await voice_ready(site, (HOURS, "internal"))
    await choose(site, check_provider=None, check_model=None)
    events = await listen(await new_turn(site), recording_of(QUESTION))
    saved = (await saved_messages(site))[-1]
    assert saved.refusal == "no_check_model" and [s.text for s in answers(events)] == [saved.text]


async def test_voice_finds_only_what_the_role_may_open(site):  # noqa: F811
    await voice_ready(site, (HOURS, "public"), (SECRET, "admin_only"))
    question = "What bonus did the Northwind board approve for the night shift?"
    events = await listen(await new_turn(site, role=Role.CLIENT), recording_of(question))
    assert "9000" not in "".join(s.text for s in answers(events))
    events = await listen(await new_turn(site), recording_of(question))
    assert "9000" in answers(events)[0].text


# Nothing worth asking


@pytest.mark.parametrize(
    "pcm",
    [
        b"",
        b"\x00" * 64_000,
        b"\x05\x00" * 32_000,
        recording_of(""),
        recording_of(" ... "),
        recording_of("[music] (noise)"),
    ],
    ids=["empty", "silence", "hiss", "no words", "punctuation", "sounds"],
)
async def test_silence_and_noise_ask_nothing(site, pcm):  # noqa: F811
    await voice_ready(site)
    events = await listen(await new_turn(site), pcm)
    assert events == [NotHeard()]
    assert await saved_messages(site) == []


async def test_silence_never_reaches_the_speech_model(site):  # noqa: F811
    class Ears(SimulatedVoice):
        async def hear(self, pcm):
            raise AssertionError("asked")

    await listen(await new_turn(site, FixedVoices(Ears())), b"\x00" * 64_000)


async def test_too_long_a_recording_is_refused(site):  # noqa: F811
    await voice_ready(site)
    events = await listen(await new_turn(site), b"\x10\x27" * (16_000 * 61))
    assert events == [Failed("audio_too_long")]


# Interruption: only what was played is kept

TWO = [
    "The Northwind clinic opens at 8:00 on Sunday [1]. ",
    "Parking at the Northwind clinic costs 5 dollars per hour [1].",
]


async def test_speaking_over_the_answer_keeps_only_what_was_played(site):  # noqa: F811
    await voice_ready(site, (HOURS, "internal"))
    site.services.pipeline.answers = Scripted(TWO)

    def cut_in(turn, event):
        if isinstance(event, Audio) and event.number == 2:
            turn.interrupt()
            return True

    events = await listen(await new_turn(site), recording_of(QUESTION), cut_in)
    after = [e for e in events if getattr(e, "number", 0) == 2]
    assert [type(e) for e in after] == [Say, Audio]
    saved = (await saved_messages(site))[-1]
    assert saved.interrupted is True and saved.stopped is False
    assert "8:00" in saved.text and "Parking" not in saved.text


async def test_interrupting_stops_the_model_and_the_voice(site):  # noqa: F811
    await voice_ready(site, (HOURS, "internal"))
    stopped = []

    class Endless(Scripted):
        async def stream(self, request):
            try:
                # A sentence is complete once the next one begins.
                yield TWO[0] + "Parking"
                await asyncio.sleep(60)
            finally:
                stopped.append("model")

    class Slow(SimulatedVoice):
        async def speak(self, text):
            try:
                yield b"\x01\x00" * 100
                await asyncio.sleep(60)
            finally:
                stopped.append("voice")

    site.services.pipeline.answers = Endless([])

    def cut_in(turn, event):
        if isinstance(event, Audio) and event.number == 1:
            turn.interrupt()

    turn = await new_turn(site, FixedVoices(Slow()))
    events = await listen(turn, recording_of(QUESTION), cut_in)
    assert sorted(stopped) == ["model", "voice"]
    # Nothing was played in full, so there is no answer to keep.
    assert events[-1] == Done(None)
    assert [m.role for m in await saved_messages(site)] == ["user"]


async def test_a_listener_that_goes_away_counts_as_an_interruption(site):  # noqa: F811
    await voice_ready(site, (HOURS, "internal"))
    site.services.pipeline.answers = Scripted(TWO)
    turn = await new_turn(site)
    stream = turn.run(recording_of(QUESTION))
    async for event in stream:
        if isinstance(event, SayEnd) and event.number == 1:
            turn.played(1)
            break
    await stream.aclose()
    saved = (await saved_messages(site))[-1]
    assert saved.interrupted is True and "Parking" not in saved.text


async def test_a_sentence_cannot_be_played_before_it_was_sent(site, monkeypatch):  # noqa: F811
    monkeypatch.setattr(turns, "PLAYBACK_GRACE_SECONDS", 0.1)
    await voice_ready(site, (HOURS, "internal"))
    site.services.pipeline.answers = Scripted(TWO[:1])

    def lie(turn, event):
        if isinstance(event, Say):
            turn.played(99)
        return True

    # Playback is never confirmed, so nothing counts as heard.
    class Brief(SimulatedVoice):
        async def speak(self, text):
            yield b"\x01\x00" * 100

    turn = await new_turn(site, FixedVoices(Brief()))
    events = await listen(turn, recording_of(QUESTION), lie)
    assert events[-1] == Done(None)


async def test_when_speech_fails_what_was_played_is_kept(site):  # noqa: F811
    await voice_ready(site, (HOURS, "internal"))
    site.services.pipeline.answers = Scripted(TWO)

    class Breaks(SimulatedVoice):
        async def speak(self, text):
            if "Parking" in text:
                raise ProviderError("provider_unreachable")
            yield b"\x01\x00" * 100

    turn = await new_turn(site, FixedVoices(Breaks()))
    late = []

    def play_late(turn, event):
        # Sentence 1 is still playing when sentence 2 fails.
        if isinstance(event, Failed):
            late.append(event.code)
            asyncio.get_running_loop().call_later(0.05, turn.played, 1)
        return True

    await listen(turn, recording_of(QUESTION), play_late)
    assert late == ["provider_unreachable"]
    saved = (await saved_messages(site))[-1]
    assert "8:00" in saved.text and saved.interrupted is True


# The wait before the first sentence


async def test_a_slow_answer_says_it_is_checking_and_times_that_apart(site, monkeypatch):  # noqa: F811
    monkeypatch.setattr(turns, "CHECKING_AFTER_SECONDS", 0.05)
    monkeypatch.setattr(turns, "CHECKING_MIN_WAIT_SECONDS", 0.05)
    await voice_ready(site, (HOURS, "internal"))

    class Late(Scripted):
        async def stream(self, request):
            await asyncio.sleep(0.5)
            yield TWO[0]

    site.services.pipeline.answers = Late([])
    turn = await new_turn(site)
    events = await listen(turn, recording_of(QUESTION))
    says = [e for e in events if isinstance(e, Say)]
    assert [s.number for s in says] == [0, 1]
    assert turn.timings["checking"] < turn.timings["first_sentence"]
    assert turn.timings["first_audio"] >= turn.timings["first_sentence"]
    saved = (await saved_messages(site))[-1]
    assert saved.text == says[1].text and saved.interrupted is False


# Rules


async def test_voice_is_off_until_both_models_are_chosen(site):  # noqa: F811
    await ready(site, (HOURS, "internal"))
    assert await listen(await new_turn(site), recording_of(QUESTION)) == [
        Failed("voice_not_set_up")
    ]


async def test_a_conversation_of_someone_else_is_not_found(site):  # noqa: F811
    await voice_ready(site)
    turn = await new_turn(site, conversation=uuid.uuid4())
    assert await listen(turn, recording_of(QUESTION)) == [Failed("not_found")]


async def test_strict_local_only_calls_no_outside_speech(site):  # noqa: F811
    await voice_ready(site, (HOURS, "internal"))
    called = []

    async def resolver(host, port):
        return [PUBLIC]

    http = SafeClient(
        resolver=resolver, transport=httpx.MockTransport(lambda request: called.append(request))
    )
    await change_workspace(
        site.services.database, uuid.UUID(site.workspace_id), strict_local_only=True
    )
    real = ProviderVoices(site.services.box, http, site.services.settings)
    for voices in (None, real):
        events = await listen(await new_turn(site, voices), recording_of(QUESTION))
        assert events == [Failed("strict_local_only")]
    assert called == []
    refused = await site.boss.http.put(settings_url(site), json=VOICE)
    assert (refused.status_code, refused.json()["detail"]) == (403, "strict_local_only")
    assert (await site.boss.http.get(settings_url(site))).json()["choices"] == []


async def test_the_workspaces_own_key_hears_and_speaks(site):  # noqa: F811
    await voice_ready(site, (HOURS, "internal"))
    requests = []

    def provider(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/transcriptions"):
            body = json.dumps({"text": QUESTION}).encode()
        else:
            body = b"\x01\x00" * 500
        return httpx.Response(200, stream=httpx.ByteStream(body))

    async def resolver(host, port):
        return [PUBLIC]

    http = SafeClient(resolver=resolver, transport=httpx.MockTransport(provider))
    voices = ProviderVoices(site.services.box, http, site.services.settings)
    events = await listen(await new_turn(site, voices), recording_of("anything"))
    said = answers(events)
    spoken = [json.loads(r.content)["input"] for r in requests[1:]]
    # The words spoken are exactly the checked sentences without their marks.
    assert spoken == [s.spoken for s in said] and "8:00" in spoken[0]
    assert all(r.headers["authorization"] == "Bearer fake-key-for-chat-tests" for r in requests)


async def test_audio_and_words_reach_no_file_and_no_log(site, caplog, settings):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    await voice_ready(site, (HOURS, "internal"))
    before = {p for p in settings.data_dir.rglob("*") if p.is_file()}
    caplog.clear()
    pcm = recording_of(QUESTION)
    events = await listen(await new_turn(site), pcm)
    new = {p for p in settings.data_dir.rglob("*") if p.is_file()} - before
    assert new == set()
    chunks = [e.pcm for e in events if isinstance(e, Audio)]
    tones = [pcm[:64], *(c[100:164] for c in chunks if len(c) > 164)]
    # Every file, including the SQLite database when it is one.
    for path in settings.data_dir.parent.rglob("*"):
        if path.is_file():
            try:
                held = path.read_bytes()
            except PermissionError:  # the vector store's lock file on Windows
                continue
            assert not any(tone in held for tone in tones), path.name
    if settings.database_url.startswith("sqlite"):
        from pathlib import Path

        database = Path(settings.database_url.split("///", 1)[1])
        for path in database.parent.glob(f"{database.name}*"):
            held = path.read_bytes()
            assert not any(tone in held for tone in tones), path.name
    assert "transcript_ms=" in caplog.text
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("app."))
    assert "Northwind" not in ours and "8:00" not in ours
