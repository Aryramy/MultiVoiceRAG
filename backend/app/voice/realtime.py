"""Realtime speech-to-speech, for v2. Nothing implements or uses this in v1.

One model hears and speaks here, so its words would reach the member before any check. An
implementation must therefore take its answers from `app.rag.pipeline`, as text and cascaded
voice do, and use the model only to hear and to read out checked sentences.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol

from app.providers.gate import Permit


@dataclass(frozen=True)
class RealtimeHeard:
    """The member finished speaking."""

    text: str


@dataclass(frozen=True)
class RealtimeAudio:
    pcm: bytes


@dataclass(frozen=True)
class RealtimeSpeechStarted:
    """The member started speaking, perhaps over the answer."""


RealtimeEvent = RealtimeHeard | RealtimeAudio | RealtimeSpeechStarted


class RealtimeSession(Protocol):
    async def send_audio(self, pcm: bytes) -> None: ...

    async def say(self, sentence: str) -> None:
        """Read out one sentence that has passed the sentence check."""

    async def interrupt(self) -> None:
        """Stop speaking and drop everything queued."""

    def events(self) -> AsyncIterator[RealtimeEvent]: ...

    async def close(self) -> None: ...


class RealtimeVoice(Protocol):
    async def connect(self, permit: Permit, model: str, voice: str) -> RealtimeSession:
        """Raises ProviderError."""
