"""What every adapter shares. Provider responses are untrusted and can echo the key.

Nothing from a response is logged or passed on except model and voice names, and any name
containing the key is dropped.
"""

import json
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import StrEnum

from app.core.safe_http import SafeClient, StreamReply, Unreachable, UnsafeEndpoint

MAX_NAMES = 2000
MAX_NAME_LENGTH = 200
# One server-sent event line, at most.
MAX_EVENT_BYTES = 1024 * 1024


class Capability(StrEnum):
    LLM = "llm"
    STT = "stt"
    TTS = "tts"
    # Reads images, so it can read scanned pages.
    VISION = "vision"


class ProviderError(Exception):
    """`code` is one of ours, safe to show and to store."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class Discovery:
    models: list[dict]
    voices: list[str]


async def get_json(
    client: SafeClient,
    url: str,
    headers: dict[str, str],
    params: dict[str, str] | None = None,
    rejected: tuple[int, ...] = (401, 403),
) -> dict:
    try:
        status, body = await client.get(url, headers, params)
    except UnsafeEndpoint as error:
        raise ProviderError(error.code) from None
    except Unreachable:
        raise ProviderError("provider_unreachable") from None
    if status in rejected:
        raise ProviderError("key_rejected")
    if status == 429:
        raise ProviderError("provider_rate_limited")
    if status != 200:
        raise ProviderError("provider_error")
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise ProviderError("provider_error") from None
    if not isinstance(data, dict):
        raise ProviderError("provider_error")
    return data


async def post(
    client: SafeClient, url: str, headers: dict[str, str], payload: dict, seconds: float
) -> tuple[int, bytes]:
    """Status and body as they came. The body is for our own checks only, never stored or
    shown: it can repeat the key."""
    sent = {**headers, "Content-Type": "application/json"}
    return await post_bytes(client, url, sent, json.dumps(payload).encode(), seconds)


async def post_bytes(
    client: SafeClient, url: str, headers: dict[str, str], body: bytes, seconds: float
) -> tuple[int, bytes]:
    """As `post`, for a body that is not JSON."""
    try:
        return await client.post(url, headers, body, seconds=seconds)
    except UnsafeEndpoint as error:
        raise ProviderError(error.code) from None
    except Unreachable:
        raise ProviderError("provider_unreachable") from None


@asynccontextmanager
async def open_stream(
    client: SafeClient,
    url: str,
    headers: dict[str, str],
    payload: dict,
    *,
    seconds: float,
    idle_seconds: float,
    params: dict[str, str] | None = None,
    accept: str = "text/event-stream",
) -> AsyncIterator[StreamReply]:
    """A streamed POST. Transport failures become our own codes; the body is never shown."""
    try:
        async with client.stream_post(
            url,
            {**headers, "Content-Type": "application/json", "Accept": accept},
            json.dumps(payload).encode(),
            params=params,
            seconds=seconds,
            idle_seconds=idle_seconds,
        ) as reply:
            yield reply
    except UnsafeEndpoint as error:
        raise ProviderError(error.code) from None
    except Unreachable:
        raise ProviderError("provider_unreachable") from None


async def sse_events(reply: StreamReply) -> AsyncIterator[dict]:
    """The JSON objects of a server-sent event stream, one per `data:` line. Comments and other
    fields are skipped; `[DONE]` ends the stream."""
    pending = b""
    async for chunk in reply.chunks():
        pending += chunk
        while b"\n" in pending:
            line, pending = pending.split(b"\n", 1)
            line = line.rstrip(b"\r")
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                return
            try:
                event = json.loads(data)
            except (ValueError, RecursionError):
                raise ProviderError("provider_error") from None
            if isinstance(event, dict):
                yield event
        if len(pending) > MAX_EVENT_BYTES:
            raise ProviderError("provider_error")


def items(data: dict, field: str) -> list[dict]:
    found = data.get(field)
    if not isinstance(found, list):
        raise ProviderError("provider_error")
    return [item for item in found if isinstance(item, dict)]


def strings(value: object) -> list[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _safe_name(name: object, api_key: str) -> bool:
    return isinstance(name, str) and 0 < len(name) <= MAX_NAME_LENGTH and api_key not in name


def discovery(
    models: Iterable[tuple[object, set[Capability]]], voices: Iterable[str], api_key: str
) -> Discovery:
    """Keep models that can do something we use. Sorted, without repeats."""
    kept = {
        name: sorted(capabilities)
        for name, capabilities in models
        if capabilities and _safe_name(name, api_key)
    }
    return Discovery(
        [{"id": name, "capabilities": kept[name]} for name in sorted(kept)[:MAX_NAMES]],
        sorted({voice for voice in voices if _safe_name(voice, api_key)})[:MAX_NAMES],
    )


def capabilities_from_name(name: str) -> set[Capability]:
    """For lists that give only names. A guess, confirmed when the model is first used."""
    lowered = name.lower()
    unused = ("realtime", "live", "embed", "moderation", "image", "dall-e", "sora", "rerank")
    if any(word in lowered for word in unused):
        return set()
    if "transcribe" in lowered or "whisper" in lowered:
        return {Capability.STT}
    if "tts" in lowered:
        return {Capability.TTS}
    if "audio" in lowered:
        return set()
    return {Capability.LLM}
