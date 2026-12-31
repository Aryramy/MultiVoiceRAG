"""Speech made on this server (VR_TTS_PROVIDER=supertonic). An engine that hums stands in for the
model, so nothing here needs its package or files, except the last tests, which run on request."""

import asyncio
import logging
import os
import threading
import uuid
from pathlib import Path

import numpy as np
import pytest

from app.core.config import Settings, TtsProvider
from app.core.safe_http import SafeClient
from app.providers import ProviderError
from app.providers.speech import SPOKEN_RATE
from app.voice import local_speech
from app.voice.local_speech import (
    LocalSpeaker,
    SpeechModelMissing,
    SupertonicEngine,
    build_speaker,
    resample,
    trimmed,
)
from app.voice.speech import LocallySpoken, SimulatedVoice, build_voices, recording_of
from app.voice.spoken_text import MAX_PIECE_CHARS, pieces
from app.voice.turn import Audio, Done, Failed
from tests.ingestion_support import change_workspace
from tests.test_chat import HOURS, Scripted, ready, site  # noqa: F401 (site is a fixture)
from tests.test_voice import (
    QUESTION,
    TWO,
    VOICE,
    FixedVoices,
    add_speech_key,
    answers,
    change_key,
    listen,
    new_turn,
    saved_messages,
    settings_url,
    voice_ready,
)

RATE = 44_100


def tone(hertz: float, seconds: float, rate: int = RATE) -> np.ndarray:
    return 0.5 * np.sin(2 * np.pi * hertz * np.arange(int(seconds * rate)) / rate)


def loudest(sound: np.ndarray, rate: int) -> float:
    """The strongest frequency in it."""
    return float(np.argmax(np.abs(np.fft.rfft(sound))) * rate / len(sound))


class Hums:
    """A quarter of a second of 440 Hz for each piece."""

    def __init__(self) -> None:
        self.loaded = False
        self.said, self.at_once, self.most = [], 0, 0

    def load(self) -> None:
        self.loaded = True

    def synthesize(self, piece):
        self.at_once += 1
        self.most = max(self.most, self.at_once)
        self.said.append(piece)
        sound = tone(440, 0.25)
        self.at_once -= 1
        return sound, RATE


# What is said


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("## **Fees**", ["Fees"]),
        ("- The *base* fee is `fixed`.", ["The base fee is fixed."]),
        ("| Cleaning | $50 |", ["Cleaning, fifty dollars"]),
        ("See [the form](https://example.com/f/1).", ["See the form."]),
        ("See https://www.example.com/a/b?c=1.", ["See example.com"]),
        ("```\n---\n|---|---|", []),
        ("...", []),
        ("The total is $14,250.50. It is due on Dec 30, 2026.", None),
    ],
)
def test_markup_is_not_read_out(text, said):
    found = [piece.words for piece in pieces(text)]
    if said is None:
        said = [
            "The total is fourteen thousand two hundred fifty dollars and fifty cents.",
            "It is due on December thirtieth, twenty twenty-six.",
        ]
    assert found == said


def test_each_sentence_has_its_language_and_voice():
    # Figures alone are read in the language before them.
    text = "The fee is 50 dollars. الرسوم 50 دولارًا. 100%. It is paid once."
    found = [(p.language, p.voice) for p in pieces(text)]
    assert found == [("en", "en"), ("ar", "ar"), ("ar", "ar"), ("en", "en")]
    mixed = pieces("abcd نعمم")
    assert [(p.language, p.voice) for p in mixed] == [("na", "en")]
    # Urdu is not Arabic to the model.
    assert pieces("یہ ٹھیک ہے")[0].language == "na"
    assert pieces("5%.")[0] == local_speech.Piece("en", "en", "five percent.")


@pytest.mark.parametrize(
    "text",
    [
        "The first invoice is $14,250.50, the second is $1,234,567.89, the third is 3.5% lower, "
        "and the last one, which is due on December 30, 2026, is SAR 9,999.75, without tax.",
        "الفاتورة الأولى 14,250.50 دولار، والثانية 1,234,567.89 دولار، والثالثة أقل بنسبة 3.5٪، "
        "والأخيرة، المستحقة في 30 ديسمبر 2026، هي 9,999.75 ريال، من دون ضريبة.",
    ],
    ids=["English", "Arabic"],
)
def test_a_long_sentence_is_spoken_in_parts_and_no_figure_is_cut(text):
    from app.voice.number_words import speak_numbers

    found = pieces(text)
    assert len(found) > 1 and all(len(p.words) <= MAX_PIECE_CHARS + 40 for p in found)
    # Together exactly the sentence, so nothing is lost and each figure was turned whole.
    assert " ".join(p.words for p in found) == speak_numbers(text, found[0].language)
    assert not any(char.isdigit() for p in found for char in p.words)


def test_words_without_a_mark_are_cut_between_two_words():
    found = pieces("word " * 200)
    assert max(len(p.words) for p in found) <= 300
    assert " ".join(p.words for p in found).split() == ["word"] * 200


# The rate


@pytest.mark.parametrize("hertz", [110, 440, 3000, 9000])
def test_the_rate_changes_and_neither_pitch_nor_length(hertz):
    before = tone(hertz, 1.0)
    after = resample(before, RATE, SPOKEN_RATE)
    assert len(after) == SPOKEN_RATE
    assert loudest(after, SPOKEN_RATE) == pytest.approx(hertz, abs=1)
    middle = slice(2000, -2000)
    assert after[middle] == pytest.approx(tone(hertz, 1.0, SPOKEN_RATE)[middle], abs=0.005)


def test_what_the_new_rate_cannot_hold_is_filtered_out():
    """Unfiltered, 15 kHz would come back as a loud 9 kHz whistle."""
    after = resample(tone(15_000, 1.0), RATE, SPOKEN_RATE)
    assert np.abs(after[2000:-2000]).max() < 0.005


@pytest.mark.parametrize("samples", [0, 1, 2, 146, 147, 148])
def test_very_short_sound_is_converted_too(samples):
    after = resample(np.ones(samples, dtype=np.float32), RATE, SPOKEN_RATE)
    assert len(after) == -(-samples * 80 // 147)
    assert resample(after, SPOKEN_RATE, SPOKEN_RATE) is after


def test_only_the_silence_around_the_words_is_shortened():
    silence, word = np.zeros(RATE), tone(440, 0.5)
    sound = np.concatenate([silence, word, silence, word, silence])
    after = trimmed(sound, RATE)
    # Both words and the pause between them, with 0.05 s before and 0.25 s after.
    assert len(after) / RATE == pytest.approx(0.05 + 0.5 + 1 + 0.5 + 0.25, abs=0.01)
    assert len(trimmed(silence, RATE)) == RATE


# The speaker


async def test_it_speaks_in_small_parts_at_the_rate_the_app_expects():
    speaker = LocalSpeaker(Hums())
    parts = [part async for part in speaker.speak("One two three. Four five six. Seven.")]
    assert all(len(part) <= local_speech.PART_BYTES and len(part) % 2 == 0 for part in parts)
    sound = np.frombuffer(b"".join(parts), dtype="<i2")
    assert len(sound) == 3 * SPOKEN_RATE // 4
    assert loudest(sound[: SPOKEN_RATE // 4], SPOKEN_RATE) == pytest.approx(440, abs=4)
    assert [part async for part in speaker.speak("...")] == []


async def test_only_one_piece_is_made_at_a_time():
    engine = Hums()
    speaker = LocalSpeaker(engine)

    async def say(text):
        return [part async for part in speaker.speak(text)]

    await asyncio.gather(*(say("One. Two. Three words.") for _ in range(4)))
    assert engine.most == 1 and len(engine.said) == 12


class Waits(Hums):
    """Its first piece takes until it is let go, as a thread that cannot be stopped."""

    def __init__(self) -> None:
        super().__init__()
        self.begun, self.go = threading.Event(), threading.Event()

    def synthesize(self, piece):
        if not self.begun.is_set():
            self.begun.set()
            self.go.wait(10)
        return super().synthesize(piece)


async def test_an_interruption_lets_go_at_once_and_says_no_more():
    engine = Waits()
    speaker = LocalSpeaker(engine)

    async def say(text):
        return [part async for part in speaker.speak(text)]

    first = asyncio.create_task(say("One word. Two words. Three words."))
    await asyncio.to_thread(engine.begun.wait, 10)
    first.cancel()
    async with asyncio.timeout(1):
        with pytest.raises(asyncio.CancelledError):
            await first
    # The next speaker waits for the thread that is still busy.
    second = asyncio.create_task(say("Next."))
    await asyncio.sleep(0.05)
    assert not second.done() and engine.said == []
    engine.go.set()
    async with asyncio.timeout(5):
        assert await second
    assert [p.words for p in engine.said] == ["One word.", "Next."]


async def test_a_failure_does_not_block_the_next_sentence():
    class Breaks(Hums):
        def synthesize(self, piece):
            if piece.words == "Bad.":
                raise ValueError("a sentence")
            return super().synthesize(piece)

    speaker = LocalSpeaker(Breaks())
    with pytest.raises(ValueError):
        [part async for part in speaker.speak("Bad.")]
    async with asyncio.timeout(5):
        assert [part async for part in speaker.speak("Good.")]


# Which speaker is used


def test_without_the_setting_nothing_is_loaded(tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path)
    assert settings.tts_provider is TtsProvider.WORKSPACE and not settings.local_speaker
    assert build_speaker(settings) is None


async def test_missing_files_stop_the_start_with_a_reason(tmp_path):
    from fastapi.testclient import TestClient

    from app.main import create_app

    settings = Settings(_env_file=None, data_dir=tmp_path, tts_provider="supertonic")
    assert settings.local_speaker
    with pytest.raises(SpeechModelMissing, match="env.example"):
        await build_speaker(settings).load()

    def start():
        with TestClient(create_app(settings)):
            pass

    with pytest.raises(SpeechModelMissing):
        await asyncio.to_thread(start)


HEARD_ONLY = VOICE | {"tts_provider": None, "tts_model": None, "tts_voice": None}


async def built_in_ready(site):  # noqa: F811
    await voice_ready(site, (HOURS, "internal"))
    saved = await site.boss.http.put(settings_url(site), json=HEARD_ONLY)
    assert saved.status_code == 200, saved.text


async def test_the_answer_is_the_same_and_spoken_here(site, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    await built_in_ready(site)
    site.services.pipeline.answers = Scripted(TWO)
    engine = Hums()
    services = site.services
    voices = build_voices(services.settings, services.box, SafeClient(), LocalSpeaker(engine))
    events = await listen(await new_turn(site, voices), recording_of(QUESTION))
    said = answers(events)
    assert isinstance(events[-1], Done) and any(isinstance(e, Audio) for e in events)
    # On the screen and in the database the figures stay figures.
    assert "8:00" in said[0].text and "8:00" in (await saved_messages(site))[-1].text
    spoken = " ".join(p.words for p in engine.said)
    assert "eight o'clock" in spoken and "five dollars per hour" in spoken
    assert "[" not in spoken
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("app."))
    assert "clinic" not in ours and "o'clock" not in ours


async def test_speaking_over_it_keeps_only_what_was_played(site):  # noqa: F811
    await voice_ready(site, (HOURS, "internal"))
    site.services.pipeline.answers = Scripted(TWO)
    voice = LocallySpoken(SimulatedVoice(), LocalSpeaker(Hums()))

    def cut_in(turn, event):
        if isinstance(event, Audio) and event.number == 2:
            turn.interrupt()
            return True

    turn = await new_turn(site, FixedVoices(voice))
    await listen(turn, recording_of(QUESTION), cut_in)
    saved = (await saved_messages(site))[-1]
    assert saved.interrupted is True
    assert "8:00" in saved.text and "Parking" not in saved.text


async def test_a_workspace_needs_only_a_listening_model(site):  # noqa: F811
    await ready(site, (HOURS, "internal"))
    await add_speech_key(site)
    saved = await site.boss.http.put(settings_url(site), json=HEARD_ONLY)
    assert saved.status_code == 200, saved.text
    sessions = f"/api/workspaces/{site.workspace_id}/voice/sessions"
    refused = await site.boss.http.post(sessions, json={})
    assert (refused.status_code, refused.json()["detail"]) == (409, "voice_not_set_up")

    services = site.services
    voices = build_voices(services.settings, services.box, SafeClient(), LocalSpeaker(Hums()))
    assert answers(await listen(await new_turn(site, voices), recording_of(QUESTION)))
    services.settings.tts_provider = TtsProvider.SUPERTONIC
    started = await site.boss.http.post(sessions, json={})
    assert started.status_code == 201, started.text


async def test_the_admin_can_switch_between_the_built_in_voice_and_a_provider(site):  # noqa: F811
    await voice_ready(site, (HOURS, "internal"))
    services, engine = site.services, Hums()
    assert (await site.boss.http.get(settings_url(site))).json()["local_speaker"] is False
    services.settings.tts_provider = TtsProvider.SUPERTONIC
    voices = build_voices(services.settings, services.box, SafeClient(), LocalSpeaker(engine))

    async def who_speaks():
        async with services.database.session(_scope(site)) as session:
            return await voices.voice(session)

    # What was chosen before the server had a voice stays chosen.
    assert (await site.boss.http.get(settings_url(site))).json().items() >= VOICE.items()
    assert isinstance(await who_speaks(), SimulatedVoice)
    for body, kind in ((HEARD_ONLY, LocallySpoken), (VOICE, SimulatedVoice)):
        saved = await site.boss.http.put(settings_url(site), json=body)
        assert saved.status_code == 200, saved.text
        assert saved.json()["local_speaker"] is True and body.items() <= saved.json().items()
        assert isinstance(await who_speaks(), kind)


async def test_a_provider_chosen_to_speak_is_checked_beside_the_built_in_voice(site):  # noqa: F811
    await voice_ready(site)
    site.services.settings.tts_provider = TtsProvider.SUPERTONIC
    half = await site.boss.http.put(settings_url(site), json=VOICE | {"tts_model": None})
    assert (half.status_code, half.json()["detail"]) == (422, "invalid_input")
    other = await site.boss.http.put(settings_url(site), json=VOICE | {"tts_voice": "Other"})
    assert (other.status_code, other.json()["detail"]) == (422, "voice_not_available")


async def test_voice_is_ready_without_a_key_that_speaks(site):  # noqa: F811
    await voice_ready(site)
    await change_key(site, models=[{"id": "a/hear", "capabilities": ["stt"]}], voices=[])
    providers = f"/api/workspaces/{site.workspace_id}/providers"
    site.services.settings.tts_provider = TtsProvider.SUPERTONIC
    assert (await site.boss.http.get(providers)).json()["features"]["tts"] is True


async def test_the_workspaces_rules_still_hold_for_who_listens(site):  # noqa: F811
    await built_in_ready(site)
    await change_workspace(
        site.services.database, uuid.UUID(site.workspace_id), strict_local_only=True
    )
    services, engine = site.services, Hums()
    voices = build_voices(services.settings, services.box, SafeClient(), LocalSpeaker(engine))
    events = await listen(await new_turn(site, voices), recording_of(QUESTION))
    assert events == [Failed("strict_local_only")] and engine.said == []


async def test_a_provider_voice_still_needs_its_own_key(site):  # noqa: F811
    """The default path is as it was: both halves are asked for."""
    await ready(site, (HOURS, "internal"))
    await add_speech_key(site)
    assert (await site.boss.http.put(settings_url(site), json=HEARD_ONLY)).status_code == 200
    with pytest.raises(ProviderError, match="voice_not_set_up"):
        async with site.services.database.session(_scope(site)) as session:
            await site.services.voices.voice(session)


def _scope(site):  # noqa: F811
    from app.db.session import Scope

    return Scope(uuid.UUID(site.workspace_id))


# The real model, on request: VR_SPEECH_MODEL_TEST is the folder with its files

MODEL = os.environ.get("VR_SPEECH_MODEL_TEST", "")


@pytest.mark.local_speech
@pytest.mark.skipif(not MODEL, reason="needs VR_SPEECH_MODEL_TEST")
async def test_the_real_model_speaks_both_languages(tmp_path):
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        tts_provider="supertonic",
        supertonic_model_dir=Path(MODEL),
        supertonic_steps=4,
    )
    made = []

    class Noted(SupertonicEngine):
        def synthesize(self, piece):
            made.append(super().synthesize(piece))
            return made[-1]

    speaker = LocalSpeaker(Noted(settings))
    await speaker.load()
    for text in (
        "The clinic opens at 8:00 on Sunday, and parking costs $14,250.50 a year.",
        "تفتح العيادة الساعة 8:00 صباحًا؛ وتبلغ الرسوم 14,250.50 دولارًا.",
        "The clinic is open. العيادة مفتوحة يوم السبت.",
        "Our plan باقة الأعمال is ready ☃ now — 100%.",
    ):
        made.clear()
        parts = [part async for part in speaker.speak(text)]
        assert made and all(rate == RATE for _, rate in made)
        expected = sum(len(trimmed(sound, rate)) / rate for sound, rate in made)
        sound = np.frombuffer(b"".join(parts), dtype="<i2")
        # The length in seconds is the model's own, so it is neither slowed down nor sped up.
        assert len(sound) / SPOKEN_RATE == pytest.approx(expected, abs=0.001)
        assert 1000 < np.abs(sound.astype(int)).max() <= 32767


@pytest.mark.local_speech
@pytest.mark.skipif(not MODEL, reason="needs VR_SPEECH_MODEL_TEST")
async def test_an_unknown_voice_stops_the_start(tmp_path):
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        tts_provider="supertonic",
        supertonic_model_dir=Path(MODEL),
        supertonic_voice_ar="Nobody",
    )
    with pytest.raises(SpeechModelMissing, match="VR_SUPERTONIC_VOICE_AR"):
        await build_speaker(settings).load()
