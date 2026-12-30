"""What every adapter shares. Provider responses are untrusted: they can echo the key or our text.

Nothing from a response is passed on except model and voice names, and any name containing the key
is dropped. Of an error, the log gets the words that `error_words` lets through.
"""

import json
import logging
import re
from collections.abc import AsyncIterator, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import StrEnum

from app.core.safe_http import SafeClient, StreamReply, Unreachable, UnsafeEndpoint

log = logging.getLogger(__name__)

MAX_NAMES = 2000
MAX_NAME_LENGTH = 200
MAX_ERROR_WORDS = 40
# A shorter piece of a key gives nothing away.
KEY_PIECE = 4
# One server-sent event line, at most.
MAX_EVENT_BYTES = 1024 * 1024


class Capability(StrEnum):
    LLM = "llm"
    STT = "stt"
    TTS = "tts"
    # Reads images, so it can read scanned pages.
    VISION = "vision"


class ProviderError(Exception):
    """`code` is one of ours, safe to show and to store. `status` is the provider's, for the log."""

    def __init__(self, code: str, status: int | None = None) -> None:
        super().__init__(code)
        self.code, self.status = code, status


@dataclass
class Discovery:
    # A model that speaks has its own "voices": empty when the provider publishes none for it.
    models: list[dict]
    # Those of all models together, to show with the key.
    voices: list[str]


# Errors


def refusal_code(
    status: int,
    said: str = "",
    key_words: tuple[str, ...] = (),
    *,
    refused: str = "provider_error",
    missing: str = "model_unavailable",
) -> str:
    """Our code for a provider's error. `said` is its text in lower case, only looked at here.
    `refused`: the request, so its model or settings, was not accepted. `missing`: nobody serves
    the model."""
    if status in (401, 403) or (status == 400 and any(w in said for w in key_words)):
        return "key_rejected"
    # OpenAI reports an empty account as too many requests, with this code.
    if status == 402 or (status == 429 and "insufficient_quota" in said):
        return "provider_no_credit"
    if status == 429:
        return "provider_rate_limited"
    if status == 404:
        return missing
    if status in (400, 422):
        return refused
    return "provider_error"


def stream_error(event: dict) -> ProviderError:
    """For an error that arrives inside a stream that began well."""
    error = event.get("error")
    status = error.get("code") if isinstance(error, dict) else None
    if not isinstance(status, int):
        return ProviderError("provider_error")
    return ProviderError(refusal_code(status), status)


def error_words(body: bytes, api_key: str, names: Iterable[str] = (), sent: str | None = "") -> str:
    """What an error says, fit for the log. A word stays only if it is plain, holds no piece of the
    key and does not occur in `sent`, the member's or document text of the request. `names`, the
    model and voice, always stay. With `sent` None, for sound and pictures, nothing can be compared,
    so only the provider's own error codes are given."""
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return "-"
    if isinstance(data, list) and data:
        data = data[0]
    error = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, str):
        error = {"message": error}
    if not isinstance(error, dict):
        return "-"
    said = [
        str(error[k]) for k in ("code", "status", "type") if isinstance(error.get(k), str | int)
    ]
    if sent is not None:
        # OpenRouter puts what the host behind it said into `metadata`.
        more = error.get("metadata")
        more = more if isinstance(more, dict) else {}
        for text in (error.get("message"), more.get("provider_name"), more.get("raw")):
            if isinstance(text, str):
                said += re.findall(r"[^\s\"'`{}\[\](),;]+", text)[:MAX_ERROR_WORDS]
    kept, names, private = [], set(names), (sent or "").casefold()
    for word in said:
        word = word.strip(".:!?")
        if word in names or _harmless(word, api_key, private):
            kept.append(word)
        elif word and kept[-1:] != ["…"]:
            kept.append("…")
    return " ".join(kept) or "-"


def _harmless(word: str, api_key: str, private: str) -> bool:
    if not re.fullmatch(r"[A-Za-z0-9_./:-]{1,60}", word):
        return False
    if any(word[i : i + KEY_PIECE] in api_key for i in range(len(word) - KEY_PIECE + 1)):
        return False
    # Long and with a digit: likely the number of an account or a request.
    if len(word) >= 8 and any(c.isdigit() for c in word):
        return False
    parts = [word, *re.split(r"[^A-Za-z0-9]+", word)]
    return not any(part.casefold() in private for part in parts if len(part) > 2 or part.isdigit())


def log_refusal(
    provider: str,
    names: tuple[str | None, ...],
    status: int,
    code: str,
    body: bytes,
    api_key: str,
    sent: str | None,
) -> None:
    given = [name for name in names if name]
    log.warning(
        "Provider refused: %s %s status=%d code=%s said: %s",
        provider,
        " ".join(ascii(name) for name in given),
        status,
        code,
        error_words(body, api_key, given, sent),
    )


# Calls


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
        raise ProviderError("key_rejected", status)
    if status != 200:
        raise ProviderError(refusal_code(status, missing="provider_error"), status)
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
    models: Iterable[tuple[object, set[Capability]]],
    voices: Mapping[str, Iterable[str]],
    api_key: str,
) -> Discovery:
    """Keep models that can do something we use, each with its own `voices`. Sorted, without
    repeats."""
    kept = {
        name: sorted(capabilities)
        for name, capabilities in models
        if capabilities and _safe_name(name, api_key)
    }
    listed, every = [], set()
    for name in sorted(kept)[:MAX_NAMES]:
        model = {"id": name, "capabilities": kept[name]}
        if Capability.TTS in kept[name]:
            own = {voice for voice in voices.get(name, ()) if _safe_name(voice, api_key)}
            model["voices"] = sorted(own)[:MAX_NAMES]
            every.update(model["voices"])
        listed.append(model)
    return Discovery(listed, sorted(every))


def published_voices(models: list[dict], voices: list[str], model: str) -> list[str] | None:
    """The voices a key's saved list gives for this model. Empty: the provider publishes none, so a
    name may be typed or left out. None: the list was saved when the voices of all models were kept
    together, so it does not say which are this one's. Testing the key again fills it in."""
    found = next((m for m in models if m["id"] == model), {})
    if "voices" in found:
        return found["voices"]
    return None if voices else []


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
