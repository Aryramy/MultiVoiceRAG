"""Any server that speaks the OpenAI API, at an address the admin supplies.

For self-hosted open-source model servers only. It is the one provider `strict_local_only`
allows, and it is not offered for OCR.
"""

from app.core.safe_http import SafeClient
from app.db.models import Provider
from app.providers import chat, speech, vision
from app.providers.base import (
    Discovery,
    ProviderError,
    capabilities_from_name,
    discovery,
    get_json,
    items,
)
from app.providers.gate import Permit


async def discover(client: SafeClient, permit: Permit) -> Discovery:
    if not permit.endpoint:
        raise ProviderError("endpoint_invalid")
    data = await get_json(
        client,
        f"{permit.endpoint.rstrip('/')}/models",
        {"Authorization": f"Bearer {permit.api_key}"},
    )
    return discovery(
        [(m.get("id"), capabilities_from_name(str(m.get("id")))) for m in items(data, "data")],
        [],
        permit.api_key,
    )


def _profile(model: str) -> vision.Profile:
    # Self-hosted servers take temperature 0 and no thinking; one that does not is retried
    # without them.
    return vision.Profile(temperature_zero=True, low_effort=True)


def _address(permit: Permit, path: str) -> str:
    if not permit.endpoint:
        raise ProviderError("endpoint_invalid")
    return f"{permit.endpoint.rstrip('/')}/{path}"


def _chat_request(permit: Permit, task: chat.ChatTask, profile: vision.Profile) -> vision.Request:
    # A model that cannot switch its thinking off counts it in the limit. With the normal limit
    # its answer would be cut off in the middle.
    limit = task.max_output_tokens
    extra: dict = {"max_tokens": max(limit, chat.REASONING_OUTPUT_TOKENS)}
    if profile.low_effort:
        extra["max_tokens"] = limit
        # Off, not low: on a small server the thinking can use up the whole output limit, and
        # the answer then arrives empty.
        extra["reasoning_effort"] = "none"
    return chat.chat_request(_address(permit, "chat/completions"), permit, task, profile, extra)


chat.register(
    Provider.COMPATIBLE,
    chat.ChatAdapter(profile=_profile, request=_chat_request, delta=chat.chat_delta),
)


# Speech servers are expected to answer in 24 kHz PCM, as OpenAI's did.
speech.register(
    Provider.COMPATIBLE,
    speech.SpeechAdapter(
        hear=lambda permit, task: speech.form_upload(
            _address(permit, "audio/transcriptions"), permit, task
        ),
        heard=speech.heard_text,
        speak=lambda permit, task: speech.speech_request(
            _address(permit, "audio/speech"), permit, task, {}
        ),
    ),
)
