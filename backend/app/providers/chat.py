"""Streaming text answers from the workspace's own language model.

Settings follow each model, as for OCR: `temperature=0` where the model takes it, otherwise the
default with low reasoning effort. No tools are offered. If a provider turns a setting down
before answering, the call is repeated once with the next simpler settings, and the process
remembers what worked.

The provider's error text is read only to choose the next step. It is never stored or shown, because
it can repeat the key or a passage. The log gets the words that `base.error_words` lets through.
"""

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

from app.core.safe_http import SafeClient
from app.db.models import Provider
from app.providers.base import (
    ProviderError,
    log_refusal,
    open_stream,
    refusal_code,
    sse_events,
    stream_error,
)
from app.providers.gate import Permit
from app.providers.vision import SETTING_WORDS, Profile, Request, simpler

MAX_ERROR_BYTES = 4000
# Reasoning models count their thinking in the output limit.
REASONING_OUTPUT_TOKENS = 4000


@dataclass(frozen=True)
class ChatTask:
    model: str
    system: str
    user: str
    max_output_tokens: int
    seconds: float
    idle_seconds: float


@dataclass(frozen=True)
class ChatAdapter:
    profile: Callable[[str], Profile]
    request: Callable[[Permit, ChatTask, Profile], Request]
    # The text in one streamed event, and whether the answer is complete. Raises ProviderError.
    delta: Callable[[dict], tuple[str, bool]]
    params: dict[str, str] | None = None
    key_words: tuple[str, ...] = ()
    # What a 404 means here.
    missing: str = "model_unavailable"


_ADAPTERS: dict[Provider, ChatAdapter] = {}
_learned: dict[tuple[Provider, str], Profile] = {}


def register(provider: Provider, adapter: ChatAdapter) -> None:
    _ADAPTERS[provider] = adapter


def forget_learned() -> None:
    """For tests."""
    _learned.clear()


def output_tokens(task: ChatTask, profile: Profile) -> int:
    return (
        max(task.max_output_tokens, REASONING_OUTPUT_TOKENS)
        if profile.low_effort
        else (task.max_output_tokens)
    )


async def stream_text(client: SafeClient, permit: Permit, task: ChatTask) -> AsyncIterator[str]:
    """The answer's text as it arrives. Raises ProviderError with one of our codes, also after
    some text was given: the caller stops there."""
    adapter = _ADAPTERS.get(permit.provider)
    if adapter is None:
        raise ProviderError("chat_not_available")
    learned = (permit.provider, task.model)
    chain = simpler(_learned.get(learned) or adapter.profile(task.model))
    for step, profile in enumerate(chain):
        request = adapter.request(permit, task, profile)
        async with open_stream(
            client,
            request.url,
            request.headers,
            request.payload,
            seconds=task.seconds,
            idle_seconds=task.idle_seconds,
            params=adapter.params,
        ) as reply:
            if reply.status == 200:
                _learned[learned] = profile
                async for event in sse_events(reply):
                    text, finished = adapter.delta(event)
                    if text:
                        yield text
                    if finished:
                        return
                # The stream ended without saying the answer was complete.
                raise ProviderError("provider_error")
            body = await reply.read(MAX_ERROR_BYTES)
        said = body.decode("utf-8", "ignore").lower()
        last = step == len(chain) - 1
        if reply.status in (400, 404, 422) and not last and any(w in said for w in SETTING_WORDS):
            continue
        code = refusal_code(
            reply.status,
            said,
            adapter.key_words,
            refused="model_refused",
            missing=adapter.missing,
        )
        log_refusal(
            permit.provider.value,
            (task.model,),
            reply.status,
            code,
            body,
            permit.api_key,
            task.user,
        )
        raise ProviderError(code, reply.status)
    raise ProviderError("provider_error")


def chat_request(
    url: str, permit: Permit, task: ChatTask, profile: Profile, extra: dict
) -> Request:
    """The streamed chat-completions form that OpenAI, OpenRouter and compatible servers share."""
    payload: dict = {
        "model": task.model,
        "messages": [
            {"role": "system", "content": task.system},
            {"role": "user", "content": task.user},
        ],
        "stream": True,
        "n": 1,
        **extra,
    }
    if profile.temperature_zero:
        payload["temperature"] = 0
    return Request(url, {"Authorization": f"Bearer {permit.api_key}"}, payload)


def chat_delta(event: dict) -> tuple[str, bool]:
    if "error" in event:
        raise stream_error(event)
    choices = event.get("choices")
    if not isinstance(choices, list) or not choices:
        # A usage report or a keep-alive.
        return "", False
    choice = choices[0] if isinstance(choices[0], dict) else {}
    delta = choice.get("delta")
    text = delta.get("content") if isinstance(delta, dict) else None
    if isinstance(delta, dict) and delta.get("refusal"):
        raise ProviderError("provider_refused")
    reason = choice.get("finish_reason")
    if reason not in (None, "stop", "length"):
        raise ProviderError("provider_refused")
    return (text if isinstance(text, str) else ""), reason is not None
