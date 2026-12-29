"""One question to a language model that judges an answer against its passages.

Only models measured on the benchmark (MEMORY.md D127) are offered, with exactly the settings
they were measured with: a setting that a provider turns down is an error here, never dropped.

One further try after a busy, broken or unreachable provider, all inside one time limit. Any
failure raises, and the caller stops the answer: nothing takes this model's place.
"""

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass

from app.core.safe_http import SafeClient
from app.db.models import Provider
from app.providers.base import ProviderError, post
from app.providers.gate import Permit
from app.providers.vision import Request, chat_answer

MAX_ERROR_BYTES = 4000
RETRY_SECONDS = 0.5


@dataclass(frozen=True)
class JudgeTask:
    model: str
    system: str
    user: str
    # JSON Schema of the reply.
    schema: dict
    max_output_tokens: int
    seconds: float


@dataclass(frozen=True)
class JudgeAdapter:
    # The models that passed the benchmark with this request.
    models: frozenset[str]
    request: Callable[[Permit, JudgeTask], Request]
    # The reply's text. Raises ProviderError for one that is blocked, cut off or empty.
    answer: Callable[[dict], tuple[str, str]] = chat_answer
    key_words: tuple[str, ...] = ()


_ADAPTERS: dict[Provider, JudgeAdapter] = {}


def register(provider: Provider, adapter: JudgeAdapter) -> None:
    _ADAPTERS[provider] = adapter


def measured(provider: Provider) -> frozenset[str]:
    adapter = _ADAPTERS.get(provider)
    return adapter.models if adapter else frozenset()


async def ask(client: SafeClient, permit: Permit, task: JudgeTask) -> str:
    adapter = _ADAPTERS.get(permit.provider)
    if adapter is None or task.model not in adapter.models:
        raise ProviderError("check_model_not_measured")
    request = adapter.request(permit, task)
    try:
        async with asyncio.timeout(task.seconds):
            try:
                return await _once(client, adapter, request, task.seconds)
            except _Passing:
                await asyncio.sleep(RETRY_SECONDS)
                return await _once(client, adapter, request, task.seconds)
    except TimeoutError:
        raise ProviderError("provider_unreachable") from None


class _Passing(ProviderError):
    """Worth one more try."""


async def _once(client: SafeClient, adapter: JudgeAdapter, request: Request, seconds: float) -> str:
    try:
        status, body = await post(client, request.url, request.headers, request.payload, seconds)
    except ProviderError as error:
        if error.code == "provider_unreachable":
            raise _Passing(error.code) from None
        raise
    if status == 429:
        raise _Passing("provider_rate_limited")
    if status >= 500:
        raise _Passing("provider_error")
    if status != 200:
        # Read only to choose a code: the provider's text can repeat the key.
        said = body[:MAX_ERROR_BYTES].decode("utf-8", "ignore").lower()
        if status in (401, 403) or (status == 400 and any(w in said for w in adapter.key_words)):
            raise ProviderError("key_rejected")
        raise ProviderError("model_unavailable" if status == 404 else "provider_error")
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise ProviderError("provider_error") from None
    if not isinstance(data, dict):
        raise ProviderError("provider_error")
    try:
        return adapter.answer(data)[0]
    except ProviderError:
        raise ProviderError("check_bad_output") from None


def chat_request(url: str, permit: Permit, task: JudgeTask, extra: dict) -> Request:
    """The chat-completions form, as the benchmark sent it."""
    payload = {
        "model": task.model,
        "messages": [
            {"role": "system", "content": task.system},
            {"role": "user", "content": task.user},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "results", "strict": True, "schema": task.schema},
        },
        "max_tokens": task.max_output_tokens,
        **extra,
    }
    return Request(url, {"Authorization": f"Bearer {permit.api_key}"}, payload)
