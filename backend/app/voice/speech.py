"""Who hears and who speaks. `VR_SPEECH_BACKEND` picks the simulated voice or the workspace's own
speech models. `VR_TTS_PROVIDER` can add a speaking model on this server, for the workspaces that
have not chosen a provider to speak. The voice turn never checks which one it has.

The workspace's rules are read here for every turn, for both backends, so a change of privacy
setting applies to the next turn.
"""

import math
from array import array
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, SpeechBackend
from app.core.crypto import SecretBox
from app.core.safe_http import SafeClient
from app.db.models import Provider, ProviderKey, VoiceSettings
from app.providers import ProviderError, speech
from app.providers.base import published_voices
from app.providers.gate import Permit, check_outside, current_workspace, stored_key_permit


class Voice(Protocol):
    async def hear(self, pcm: bytes) -> str:
        """What was said in this 16 kHz audio. Raises ProviderError."""

    def speak(self, text: str) -> AsyncIterator[bytes]:
        """The text as 24 kHz audio. Raises ProviderError."""


class Speaker(Protocol):
    """A speaking model on this server, for the workspaces that chose no other."""

    def speak(self, text: str) -> AsyncIterator[bytes]:
        """The text as 24 kHz audio."""


class Voices(Protocol):
    async def voice(self, session: AsyncSession) -> Voice:
        """The workspace's chosen voice, through the provider gate. Raises ProviderError."""


async def chosen_voice(session: AsyncSession, local_speaker: bool = False) -> VoiceSettings:
    """With a local speaker, choosing no provider to speak means that one."""
    chosen = await session.scalar(select(VoiceSettings))
    if chosen is None or not (chosen.stt_provider and chosen.stt_model):
        raise ProviderError("voice_not_set_up")
    used = [chosen.stt_provider]
    if chosen.tts_provider or not local_speaker:
        if not (chosen.tts_provider and chosen.tts_model):
            raise ProviderError("voice_not_set_up")
        used.append(chosen.tts_provider)
        key = await session.scalar(
            select(ProviderKey).where(ProviderKey.provider == chosen.tts_provider)
        )
        voices = published_voices(key.models, key.voices, chosen.tts_model) if key else None
        if voices and chosen.tts_voice not in voices:
            # Saved before voices were checked against the model, or withdrawn since.
            raise ProviderError("voice_not_supported" if chosen.tts_voice else "voice_not_set_up")
    workspace = await current_workspace(session)
    for name in used:
        provider = Provider(name)
        check_outside(workspace, provider)
        if provider is Provider.GEMINI and not chosen.paid_tier_confirmed:
            raise ProviderError("gemini_paid_tier_required")
    return chosen


class LocallySpoken:
    """Heard by the voice it is given, spoken by this server."""

    def __init__(self, ears: Voice, speaker: Speaker) -> None:
        self.ears, self.speaker = ears, speaker

    async def hear(self, pcm: bytes) -> str:
        return await self.ears.hear(pcm)

    def speak(self, text: str) -> AsyncIterator[bytes]:
        return self.speaker.speak(text)


class ProviderVoice:
    def __init__(
        self,
        client: SafeClient,
        ears: Permit,
        mouth: Permit | None,
        chosen: VoiceSettings,
        settings: Settings,
    ) -> None:
        self.client, self.ears, self.mouth, self.settings = client, ears, mouth, settings
        self.stt_model, self.tts_model = chosen.stt_model, chosen.tts_model
        self.tts_voice = chosen.tts_voice

    async def hear(self, pcm: bytes) -> str:
        task = speech.HearTask(self.stt_model, pcm, self.settings.transcript_seconds)
        return await speech.transcribe(self.client, self.ears, task)

    async def speak(self, text: str) -> AsyncIterator[bytes]:
        task = speech.SpeakTask(
            self.tts_model,
            self.tts_voice,
            text,
            self.settings.speech_seconds,
            self.settings.speech_idle_seconds,
        )
        async with aclosing(speech.synthesize(self.client, self.mouth, task)) as pieces:
            async for piece in pieces:
                yield piece


class ProviderVoices:
    def __init__(
        self,
        box: SecretBox,
        client: SafeClient,
        settings: Settings,
        speaker: Speaker | None = None,
    ) -> None:
        self.box, self.client, self.settings = box, client, settings
        self.speaker = speaker

    async def voice(self, session: AsyncSession) -> Voice:
        chosen = await chosen_voice(session, self.speaker is not None)
        ears = await stored_key_permit(session, self.box, Provider(chosen.stt_provider))
        if self.speaker is not None and chosen.tts_provider is None:
            heard = ProviderVoice(self.client, ears, None, chosen, self.settings)
            return LocallySpoken(heard, self.speaker)
        mouth = await stored_key_permit(session, self.box, Provider(chosen.tts_provider))
        return ProviderVoice(self.client, ears, mouth, chosen, self.settings)


# Simulated: calls nobody

_MAGIC = [12000, -12000, 9000, -9000]
_TONE_HZ = 220
_SECONDS_PER_CHAR = 0.02


def recording_of(text: str) -> bytes:
    """Audio that the simulated voice hears as this text. For tests: it is not speech."""
    data = text.encode()
    samples = array("h", [*_MAGIC, len(data), *(byte * 64 for byte in data)])
    # Long enough to count as speech.
    samples.extend([0] * (speech.HEARD_RATE // 2))
    return samples.tobytes()


class SimulatedVoice:
    """Hears only `recording_of`, and speaks a tone as long as the text."""

    async def hear(self, pcm: bytes) -> str:
        samples = array("h", pcm)
        start = len(_MAGIC)
        if list(samples[:start]) != _MAGIC:
            return ""
        data = samples[start + 1 : start + 1 + samples[start]]
        return bytes(sample // 64 for sample in data).decode()

    async def speak(self, text: str) -> AsyncIterator[bytes]:
        rate = speech.SPOKEN_RATE
        total = int(len(text) * _SECONDS_PER_CHAR * rate)
        step = rate // 10
        for start in range(0, total, step):
            yield array(
                "h",
                (
                    int(4000 * math.sin(2 * math.pi * _TONE_HZ * n / rate))
                    for n in range(start, min(start + step, total))
                ),
            ).tobytes()


class SimulatedVoices:
    def __init__(self, speaker: Speaker | None = None) -> None:
        self.speaker = speaker

    async def voice(self, session: AsyncSession) -> Voice:
        chosen = await chosen_voice(session, self.speaker is not None)
        voice = SimulatedVoice()
        if self.speaker is not None and chosen.tts_provider is None:
            return LocallySpoken(voice, self.speaker)
        return voice


def build_voices(
    settings: Settings, box: SecretBox, client: SafeClient, speaker: Speaker | None = None
) -> Voices:
    if settings.speech_backend is SpeechBackend.PROVIDER:
        return ProviderVoices(box, client, settings, speaker)
    return SimulatedVoices(speaker)
