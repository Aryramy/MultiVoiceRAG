"""Reading one image with a provider's vision model, returning JSON that fits a fixed schema.

Settings follow each model. `temperature=0` where the model takes it; otherwise the default,
with low thinking effort. Every model gets the strict schema and no tools. If a provider turns
a setting down, the call is repeated once with the next simpler settings, and the process
remembers what worked: a model is never refused over temperature.

The provider's error text is read only to choose the next step. It is never stored, logged or
shown, because it can repeat the key.
"""

import base64
import json
from collections.abc import Callable
from dataclasses import dataclass, replace

from app.core.safe_http import SafeClient
from app.db.models import Provider
from app.providers.base import ProviderError, post
from app.providers.gate import Permit

MAX_ERROR_BYTES = 4000
# Words a provider uses when it turns down one of the settings below. OpenRouter says only
# "parameters" when no provider takes them all. A wrong guess costs one refused call.
SETTING_WORDS = ("temperature", "reasoning", "thinking", "effort", "budget", "parameter")


@dataclass(frozen=True)
class Profile:
    temperature_zero: bool
    low_effort: bool


@dataclass(frozen=True)
class ImageTask:
    model: str
    system: str
    instruction: str
    png: bytes
    # JSON Schema of the answer: an object of string fields, some with a fixed list of values.
    schema: dict
    max_chars: int
    max_output_tokens: int
    seconds: float

    @property
    def png_base64(self) -> str:
        return base64.b64encode(self.png).decode()


@dataclass(frozen=True)
class Reply:
    data: dict[str, str]
    model_version: str


@dataclass(frozen=True)
class Request:
    url: str
    headers: dict[str, str]
    payload: dict


@dataclass(frozen=True)
class VisionAdapter:
    profile: Callable[[str], Profile]
    request: Callable[[Permit, ImageTask, Profile], Request]
    # The answer's JSON text and the model version the provider reports. Raises ProviderError.
    answer: Callable[[dict], tuple[str, str]]
    # Words in a 400 answer that mean the key was refused.
    key_words: tuple[str, ...] = ()


_ADAPTERS: dict[Provider, VisionAdapter] = {}
# What worked for each provider and model, so later pages skip refused settings.
_learned: dict[tuple[Provider, str], Profile] = {}


def register(provider: Provider, adapter: VisionAdapter) -> None:
    _ADAPTERS[provider] = adapter


def simpler(profile: Profile) -> list[Profile]:
    """This profile, then without temperature 0, then without the effort setting."""
    chain = [profile]
    if chain[-1].temperature_zero:
        chain.append(replace(chain[-1], temperature_zero=False))
    if chain[-1].low_effort:
        chain.append(replace(chain[-1], low_effort=False))
    return chain


def forget_learned() -> None:
    """For tests."""
    _learned.clear()


async def read_image(client: SafeClient, permit: Permit, task: ImageTask) -> Reply:
    adapter = _ADAPTERS.get(permit.provider)
    if adapter is None:
        raise ProviderError("ocr_not_available")
    learned = (permit.provider, task.model)
    chain = simpler(_learned.get(learned) or adapter.profile(task.model))
    for step, profile in enumerate(chain):
        request = adapter.request(permit, task, profile)
        status, body = await post(
            client, request.url, request.headers, request.payload, task.seconds
        )
        if status == 200:
            reply = _reply(adapter, task, body)
            _learned[learned] = profile
            return reply
        said = body[:MAX_ERROR_BYTES].decode("utf-8", "ignore").lower()
        last = step == len(chain) - 1
        if status in (400, 404, 422) and not last and any(w in said for w in SETTING_WORDS):
            continue
        raise ProviderError(_error_code(adapter, status, said))
    raise ProviderError("provider_error")


def _error_code(adapter: VisionAdapter, status: int, said: str) -> str:
    if status in (401, 403) or (status == 400 and any(w in said for w in adapter.key_words)):
        return "key_rejected"
    if status == 429:
        return "provider_rate_limited"
    if status in (400, 404, 422) and "image" in said:
        return "model_cannot_read_images"
    if status == 404:
        # A model can stay on the provider's list after it stops serving this key.
        return "model_unavailable"
    return "provider_error"


def _reply(adapter: VisionAdapter, task: ImageTask, body: bytes) -> Reply:
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise ProviderError("provider_error") from None
    if not isinstance(data, dict):
        raise ProviderError("provider_error")
    text, model_version = adapter.answer(data)
    return Reply(check_answer(text, task.schema, task.max_chars), model_version[:200])


def check_answer(text: str, schema: dict, max_chars: int) -> dict[str, str]:
    """Exactly the schema's fields, each a string within its allowed values. Nothing else."""
    try:
        found = json.loads(text)
    except (ValueError, RecursionError, TypeError):
        raise ProviderError("ocr_bad_output") from None
    fields: dict = schema["properties"]
    if not isinstance(found, dict) or set(found) != set(fields):
        raise ProviderError("ocr_bad_output")
    for name, rule in fields.items():
        value = found[name]
        if not isinstance(value, str) or len(value) > max_chars:
            raise ProviderError("ocr_bad_output")
        if "enum" in rule and value not in rule["enum"]:
            raise ProviderError("ocr_bad_output")
    return found


def chat_request(
    url: str, permit: Permit, task: ImageTask, profile: Profile, extra: dict
) -> Request:
    """The chat-completions form that OpenAI and OpenRouter share. No tools are offered."""
    image = {"url": f"data:image/png;base64,{task.png_base64}", "detail": "high"}
    payload: dict = {
        "model": task.model,
        "messages": [
            {"role": "system", "content": task.system},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": task.instruction},
                    {"type": "image_url", "image_url": image},
                ],
            },
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "page", "strict": True, "schema": task.schema},
        },
        "n": 1,
        **extra,
    }
    if profile.temperature_zero:
        payload["temperature"] = 0
    return Request(url, {"Authorization": f"Bearer {permit.api_key}"}, payload)


def chat_answer(data: dict) -> tuple[str, str]:
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ProviderError("provider_error")
    choice = choices[0]
    message = choice.get("message")
    if not isinstance(message, dict) or message.get("refusal"):
        raise ProviderError("ocr_bad_output")
    # "length": cut off, so the JSON is incomplete.
    if choice.get("finish_reason") != "stop":
        raise ProviderError("ocr_bad_output")
    content = message.get("content")
    if not isinstance(content, str):
        raise ProviderError("ocr_bad_output")
    model = data.get("model")
    return content, model if isinstance(model, str) else ""
