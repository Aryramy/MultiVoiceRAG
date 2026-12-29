"""One spoken question and its spoken answer.

Speech at each end of the one answering pipeline, and nothing else: the question is written down,
`app.rag.pipeline` answers it, and each sentence that passed its check is read out without its
citation marks. There is no other way to an answer here.

Whoever plays the audio calls `played` after each sentence that was heard in full, and
`interrupt` when the member speaks over it. Interrupting stops speech, generation and everything
queued. Only sentences played in full are saved.

Audio stays in memory. Logs and usage events hold timings only, never words.
"""

import asyncio
import logging
import re
import time
import uuid
from array import array
from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing
from dataclasses import dataclass, replace

import anyio

from app.db.models import UsageEvent
from app.db.session import Database, Scope
from app.providers import ProviderError
from app.providers.speech import HEARD_RATE, SAMPLE_BYTES, SPOKEN_RATE
from app.rag import replies
from app.rag.answering import (
    ConversationNotFound,
    Delivery,
    Part,
    add_question,
    own_conversation,
)
from app.rag.check import without_marks
from app.rag.pipeline import (
    Asker,
    CitedPassage,
    Pipeline,
    Searched,
    SentenceOut,
    Started,
    Understood,
)
from app.rag.router import Turn
from app.voice.speech import Voice, Voices

log = logging.getLogger(__name__)

MAX_HEARD_SECONDS = 60
MIN_HEARD_SECONDS = 0.2
# Of 32,767. Speech models invent words when they are given silence.
MIN_PEAK = 100
MAX_TRANSCRIPT_CHARS = 4000
# Without a sentence by then, a fixed phrase says the documents are being checked. It is timed on
# its own and never counts as the answer's first audio.
CHECKING_AFTER_SECONDS = 1.5
CHECKING_MIN_WAIT_SECONDS = 0.3
CHECKING = 0
# How long after the audio's own length to wait for word that it was played.
PLAYBACK_GRACE_SECONDS = 10
# Backpressure: audio does not pile up for a listener that is not taking it.
QUEUED_EVENTS = 64
# What speech models write for sounds that are not words, such as [music] or (noise).
SOUND = re.compile(r"\[[^\]]*\]|\([^)]*\)|<[^>]*>|\*[^*]*\*")


# Events, in the order they can come


@dataclass(frozen=True)
class NotHeard:
    """Silence or noise. Nothing was asked and nothing is saved."""


@dataclass(frozen=True)
class Heard:
    conversation_id: uuid.UUID
    text: str


@dataclass(frozen=True)
class Say:
    """A sentence is about to be spoken. Number 0 is the "checking" phrase, not an answer."""

    number: int
    text: str
    spoken: str
    citations: tuple[CitedPassage, ...] = ()


@dataclass(frozen=True)
class Audio:
    number: int
    pcm: bytes


@dataclass(frozen=True)
class SayEnd:
    number: int


@dataclass(frozen=True)
class Failed:
    code: str


@dataclass(frozen=True)
class Done:
    # Empty when no sentence was played in full.
    message_id: uuid.UUID | None


Event = NotHeard | Heard | Say | Audio | SayEnd | Failed | Done


def is_speech(pcm: bytes) -> bool:
    """Whether there is anything worth sending to a speech model."""
    if len(pcm) < MIN_HEARD_SECONDS * HEARD_RATE * SAMPLE_BYTES:
        return False
    samples = array("h", pcm)
    return max(max(samples), -min(samples)) >= MIN_PEAK


def has_words(transcript: str) -> bool:
    return any(char.isalnum() for char in SOUND.sub(" ", transcript))


class VoiceTurn:
    def __init__(
        self,
        database: Database,
        pipeline: Pipeline,
        voices: Voices,
        asker: Asker,
        conversation_id: uuid.UUID | None = None,
    ) -> None:
        self.database, self.pipeline, self.voices = database, pipeline, voices
        self.asker = replace(asker, source="voice")
        self.conversation_id = conversation_id
        # Milliseconds from the end of the member's speech to each stage.
        self.timings: dict[str, int] = {}
        self._out: asyncio.Queue[Event | None] = asyncio.Queue(QUEUED_EVENTS)
        self._work: asyncio.Task | None = None
        self._delivery: Delivery | None = None
        self._language = asker.screen_language
        self._started = 0.0
        self._audio_seconds = 0.0
        self._said = self._played = 0
        # `complete`: every sentence was spoken. `ended`: no more will be, also after a failure.
        self._complete = self._ended = self._interrupted = self._closed = False
        self._heard_all = asyncio.Event()

    # For whoever plays the audio

    def played(self, number: int) -> None:
        """This sentence, and every one before it, was played in full."""
        if self._interrupted or self._closed:
            return
        self._played = max(self._played, min(number, self._said))
        self._check_heard_all()

    def interrupt(self) -> None:
        """The member spoke over the answer."""
        if self._interrupted or self._closed:
            return
        self._interrupted = True
        if self._work is not None:
            self._work.cancel()
        while not self._out.empty():
            self._out.get_nowait()
        self._out.put_nowait(None)
        self._heard_all.set()

    async def run(self, pcm: bytes) -> AsyncIterator[Event]:
        """`pcm` is the whole question, 16 kHz. Closing this early counts as an interruption."""
        self._started = time.monotonic()
        self._work = asyncio.create_task(self._produce(pcm))
        saved = False
        try:
            while (event := await self._out.get()) is not None:
                if isinstance(event, SayEnd):
                    # Handed over in full, so from here on it can be reported as played.
                    self._said = event.number
                yield event
            await self._wait_for_playback()
            message_id = await self._finish()
            saved = True
            if self._delivery is not None:
                yield Done(message_id)
        finally:
            # Shielded: when the listener goes away this is cancelled, and what was played must
            # still be saved.
            with anyio.CancelScope(shield=True):
                if not saved:
                    await self._finish()

    # Inside

    async def _finish(self) -> uuid.UUID | None:
        self._closed = True
        self._work.cancel()
        await asyncio.gather(self._work, return_exceptions=True)
        if self._delivery is None:
            return None
        await self._record()
        return await self._delivery.save(self.database, self._played, not self._all_played())

    def _all_played(self) -> bool:
        return self._complete and self._played == len(self._delivery.parts)

    def _check_heard_all(self) -> None:
        if self._ended and self._played == self._said:
            self._heard_all.set()

    async def _wait_for_playback(self) -> None:
        self._ended = True
        self._check_heard_all()
        try:
            async with asyncio.timeout(self._audio_seconds + PLAYBACK_GRACE_SECONDS):
                await self._heard_all.wait()
        except TimeoutError:
            log.warning("Playback was never confirmed: %s", self.asker.workspace_id)

    def _mark(self, stage: str) -> None:
        self.timings.setdefault(stage, int((time.monotonic() - self._started) * 1000))

    async def _produce(self, pcm: bytes) -> None:
        try:
            await self._turn(pcm)
        except ProviderError as error:
            log.info("Voice failed: %s %s", self.asker.workspace_id, error.code)
            await self._out.put(Failed(error.code))
        except ConversationNotFound:
            await self._out.put(Failed("not_found"))
        except Exception as error:
            log.error("Voice failed: %s", type(error).__name__)
            await self._out.put(Failed("unknown"))
        await self._out.put(None)

    async def _turn(self, pcm: bytes) -> None:
        pcm = pcm[: len(pcm) - len(pcm) % SAMPLE_BYTES]
        if len(pcm) > MAX_HEARD_SECONDS * HEARD_RATE * SAMPLE_BYTES:
            raise ProviderError("audio_too_long")
        if not is_speech(pcm):
            await self._out.put(NotHeard())
            return
        scope = Scope(self.asker.workspace_id, self.asker.user_id)
        async with self.database.session(scope) as session:
            if self.conversation_id is not None:
                await own_conversation(session, self.asker.user_id, self.conversation_id)
            voice = await self.voices.voice(session)
        # No transaction stays open while a provider works.
        question = (await voice.hear(pcm)).strip()[:MAX_TRANSCRIPT_CHARS]
        self._mark("transcript")
        if not has_words(question):
            await self._out.put(NotHeard())
            return
        async with self.database.session(scope) as session:
            asked = await add_question(session, self.asker, question, self.conversation_id)
        self._delivery = Delivery(self.asker, asked.conversation_id)
        await self._out.put(Heard(asked.conversation_id, question))
        await self._answer(voice, question, asked.earlier)
        self._complete = True

    async def _answer(self, voice: Voice, question: str, earlier: Sequence[Turn]) -> None:
        # Read ahead: the next sentence is written and checked while this one is spoken.
        ready: asyncio.Queue[Part | None] = asyncio.Queue()
        reader = asyncio.create_task(self._read(question, earlier, ready))
        try:
            waited = time.monotonic() - self._started
            limit = max(CHECKING_AFTER_SECONDS - waited, CHECKING_MIN_WAIT_SECONDS)
            try:
                async with asyncio.timeout(limit):
                    part = await ready.get()
            except TimeoutError:
                phrase = replies.CHECKING[self._language]
                await self._say(voice, Say(CHECKING, phrase, phrase))
                part = await ready.get()
            number = 0
            while part is not None:
                number += 1
                citations = part.citations if isinstance(part, SentenceOut) else ()
                say = Say(number, part.text, without_marks(part.text), citations)
                await self._say(voice, say)
                part = await ready.get()
            await reader
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)

    async def _read(self, question: str, earlier: Sequence[Turn], ready: asyncio.Queue) -> None:
        try:
            async with aclosing(self.pipeline.answer(self.asker, question, earlier)) as events:
                async for event in events:
                    if isinstance(event, Started):
                        self._language = event.language
                    elif isinstance(event, Searched):
                        self._mark("search")
                    elif isinstance(event, Understood):
                        # Saved with the answer, not spoken.
                        self._delivery.add(event)
                    else:
                        self._mark("first_sentence")
                        self._delivery.add(event)
                        ready.put_nowait(event)
        finally:
            ready.put_nowait(None)

    async def _say(self, voice: Voice, say: Say) -> None:
        await self._out.put(say)
        async with aclosing(voice.speak(say.spoken)) as pieces:
            async for pcm in pieces:
                self._mark("checking" if say.number == CHECKING else "first_audio")
                self._audio_seconds += len(pcm) / (SPOKEN_RATE * SAMPLE_BYTES)
                await self._out.put(Audio(say.number, pcm))
        await self._out.put(SayEnd(say.number))

    async def _record(self) -> None:
        log.info(
            "Voice: %s played=%d of=%d interrupted=%s %s",
            self.asker.workspace_id,
            self._played,
            len(self._delivery.parts),
            self._interrupted,
            " ".join(f"{stage}_ms={ms}" for stage, ms in self.timings.items()),
        )
        try:
            scope = Scope(self.asker.workspace_id, self.asker.user_id)
            async with self.database.session(scope) as session:
                session.add_all(
                    UsageEvent(user_id=self.asker.user_id, kind=f"voice_{stage}", latency_ms=ms)
                    for stage, ms in self.timings.items()
                )
                await session.commit()
        except Exception as error:
            log.error("Usage not recorded: %s", type(error).__name__)
