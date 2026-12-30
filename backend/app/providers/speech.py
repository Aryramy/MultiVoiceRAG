"""Speech to text and text to speech with the workspace's own providers.

Audio is 16-bit little-endian mono PCM: 16 kHz from the member, 24 kHz to them. It exists in
memory only: nothing here writes, logs or keeps it, and requests ask the provider not to keep it
where the provider offers that.

A voice must read a checked sentence word for word. Models that answer or rephrase are not used
for speech: OpenAI's remaining voices are such models, so it has no text to speech here.

The provider's error text is never stored or shown, because it can repeat the key or what is being
said. The log gets the words that `base.error_words` lets through.
"""

import base64
import binascii
import json
import re
import secrets
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

from app.core.safe_http import SafeClient
from app.db.models import Provider
from app.providers.base import (
    Capability,
    ProviderError,
    log_refusal,
    open_stream,
    post_bytes,
    refusal_code,
    sse_events,
)
from app.providers.gate import Permit

HEARD_RATE = 16_000
SPOKEN_RATE = 24_000
SAMPLE_BYTES = 2
MAX_ERROR_BYTES = 4000
MAX_TRANSCRIPT_BYTES = 256 * 1024
RATE = re.compile(r"rate=(\d+)")


@dataclass(frozen=True)
class HearTask:
    model: str
    pcm: bytes
    seconds: float


@dataclass(frozen=True)
class SpeakTask:
    model: str
    # None: the model's own default. Some models turn a request down that names a voice.
    voice: str | None
    text: str
    seconds: float
    idle_seconds: float


@dataclass(frozen=True)
class Upload:
    url: str
    headers: dict[str, str]
    body: bytes


@dataclass(frozen=True)
class SpeakRequest:
    url: str
    headers: dict[str, str]
    payload: dict
    # Reads one server-sent event: its audio, and whether the speech is complete. None when the
    # answer's body is the audio itself.
    event: Callable[[dict], tuple[bytes, bool]] | None = None


def _any_model(model: str, capability: Capability) -> bool:
    return True


@dataclass(frozen=True)
class SpeechAdapter:
    hear: Callable[[Permit, HearTask], Upload]
    # The transcript in the provider's answer. Raises ProviderError.
    heard: Callable[[dict], str]
    speak: Callable[[Permit, SpeakTask], SpeakRequest] | None = None
    # Narrows what a key's saved model list claims.
    usable: Callable[[str, Capability], bool] = _any_model
    key_words: tuple[str, ...] = ()
    # What a 404 means here.
    missing: str = "speech_model_unavailable"


_ADAPTERS: dict[Provider, SpeechAdapter] = {}


def register(provider: Provider, adapter: SpeechAdapter) -> None:
    _ADAPTERS[provider] = adapter


def usable(provider: Provider, model: str, capability: Capability) -> bool:
    """Whether voice may use this model. Key lists saved earlier can claim more."""
    if capability not in (Capability.STT, Capability.TTS):
        return True
    adapter = _ADAPTERS.get(provider)
    if adapter is None or (capability is Capability.TTS and adapter.speak is None):
        return False
    return adapter.usable(model, capability)


async def transcribe(client: SafeClient, permit: Permit, task: HearTask) -> str:
    """What was said. Empty when the provider heard nothing."""
    adapter = _ADAPTERS.get(permit.provider)
    if adapter is None:
        raise ProviderError("speech_not_available")
    upload = adapter.hear(permit, task)
    status, body = await post_bytes(client, upload.url, upload.headers, upload.body, task.seconds)
    if status != 200:
        raise _refusal(adapter, permit, (task.model,), status, body[:MAX_ERROR_BYTES], None)
    if len(body) > MAX_TRANSCRIPT_BYTES:
        raise ProviderError("provider_error")
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise ProviderError("provider_error") from None
    if not isinstance(data, dict):
        raise ProviderError("provider_error")
    return adapter.heard(data)


async def synthesize(client: SafeClient, permit: Permit, task: SpeakTask) -> AsyncIterator[bytes]:
    """The speech as it arrives, in whole samples. Raises ProviderError, also halfway."""
    adapter = _ADAPTERS.get(permit.provider)
    if adapter is None or adapter.speak is None:
        raise ProviderError("speech_not_available")
    request = adapter.speak(permit, task)
    async with open_stream(
        client,
        request.url,
        request.headers,
        request.payload,
        seconds=task.seconds,
        idle_seconds=task.idle_seconds,
        accept="text/event-stream" if request.event else "*/*",
    ) as reply:
        if reply.status != 200:
            body = await reply.read(MAX_ERROR_BYTES)
            names = (task.model, task.voice)
            raise _refusal(adapter, permit, names, reply.status, body, task.text)
        rate = RATE.search(reply.content_type)
        if rate and int(rate.group(1)) != SPOKEN_RATE:
            # Played at the wrong speed it would be unintelligible.
            raise ProviderError("voice_not_supported")
        pieces = _from_events(reply, request.event) if request.event else reply.chunks()
        half, heard = b"", False
        async for piece in pieces:
            piece = half + piece
            whole = len(piece) - len(piece) % SAMPLE_BYTES
            piece, half = piece[:whole], piece[whole:]
            if piece:
                heard = True
                yield piece
        if not heard:
            raise ProviderError("provider_error")


async def _from_events(reply, read) -> AsyncIterator[bytes]:
    async for event in sse_events(reply):
        audio, finished = read(event)
        if audio:
            yield audio
        if finished:
            return
    # The stream ended without saying the speech was complete.
    raise ProviderError("provider_error")


def _refusal(
    adapter: SpeechAdapter,
    permit: Permit,
    names: tuple[str | None, ...],
    status: int,
    body: bytes,
    sent: str | None,
) -> ProviderError:
    code = refusal_code(
        status,
        body.decode("utf-8", "ignore").lower(),
        adapter.key_words,
        refused="speech_refused",
        missing=adapter.missing,
    )
    log_refusal(permit.provider.value, names, status, code, body, permit.api_key, sent)
    return ProviderError(code, status)


def decoded(data: object) -> bytes:
    if not isinstance(data, str):
        return b""
    try:
        return base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise ProviderError("provider_error") from None


def wav(pcm: bytes, rate: int = HEARD_RATE) -> bytes:
    """The samples with a WAV header, built in memory."""

    def number(value: int, size: int) -> bytes:
        return value.to_bytes(size, "little")

    return b"".join(
        (
            b"RIFF",
            number(36 + len(pcm), 4),
            b"WAVEfmt ",
            number(16, 4),
            number(1, 2),
            number(1, 2),
            number(rate, 4),
            number(rate * SAMPLE_BYTES, 4),
            number(SAMPLE_BYTES, 2),
            number(8 * SAMPLE_BYTES, 2),
            b"data",
            number(len(pcm), 4),
            pcm,
        )
    )


# The form OpenAI and compatible servers share


def form_upload(url: str, permit: Permit, task: HearTask) -> Upload:
    """A multipart form. The language is left for the model to detect."""
    boundary = f"voicerag-{secrets.token_hex(16)}"
    fields = {"model": task.model, "response_format": "json"}
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        for name, value in fields.items()
    ]
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="speech.wav"\r\n'
        "Content-Type: audio/wav\r\n\r\n".encode()
    )
    parts += [wav(task.pcm), f"\r\n--{boundary}--\r\n".encode()]
    headers = {
        "Authorization": f"Bearer {permit.api_key}",
        "Content-Type": f"multipart/form-data; boundary={boundary}",
    }
    return Upload(url, headers, b"".join(parts))


def heard_text(data: dict) -> str:
    text = data.get("text")
    if not isinstance(text, str):
        raise ProviderError("provider_error")
    return text


def speech_request(url: str, permit: Permit, task: SpeakTask, extra: dict) -> SpeakRequest:
    payload = {"model": task.model, "input": task.text, "response_format": "pcm", **extra}
    if task.voice:
        payload["voice"] = task.voice
    return SpeakRequest(url, {"Authorization": f"Bearer {permit.api_key}"}, payload)
