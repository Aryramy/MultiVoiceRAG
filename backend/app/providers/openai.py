"""OpenAI. Its model list says nothing about images, so reading images is guessed from the name and
confirmed on first use.

It is used to hear, not to speak: its text-to-speech models end on 6 January 2027, and the
realtime model it names instead may not read a text word for word, so a checked sentence could
change on its way to the member.
"""

from app.core.safe_http import SafeClient
from app.db.models import Provider
from app.providers import chat, speech, vision
from app.providers.base import (
    Capability,
    Discovery,
    capabilities_from_name,
    discovery,
    get_json,
    items,
)
from app.providers.gate import Permit

BASE = "https://api.openai.com/v1"
# Families that read images. Their small reasoning models from before o4 do not.
READS_IMAGES = ("gpt-4o", "chatgpt-4o", "gpt-4.1", "gpt-4.5", "gpt-5", "o1", "o3", "o4")
NO_IMAGES = ("o1-mini", "o3-mini", "audio", "search", "transcribe", "tts")
# Reasoning models: they take only the default temperature.
REASONING = ("gpt-5", "o1", "o3", "o4")


def _capabilities(name: str) -> set[Capability]:
    found = capabilities_from_name(name) - {Capability.TTS}
    lowered = name.lower()
    if (
        Capability.LLM in found
        and lowered.startswith(READS_IMAGES)
        and not any(word in lowered for word in NO_IMAGES)
    ):
        found.add(Capability.VISION)
    return found


async def discover(client: SafeClient, permit: Permit) -> Discovery:
    data = await get_json(client, f"{BASE}/models", {"Authorization": f"Bearer {permit.api_key}"})
    models = [(m.get("id"), _capabilities(str(m.get("id")))) for m in items(data, "data")]
    return discovery(models, [], permit.api_key)


def _profile(model: str) -> vision.Profile:
    if model.lower().startswith(REASONING):
        return vision.Profile(temperature_zero=False, low_effort=True)
    return vision.Profile(temperature_zero=True, low_effort=False)


def _request(permit: Permit, task: vision.ImageTask, profile: vision.Profile) -> vision.Request:
    # store=False: OpenAI keeps no copy of the request for its dashboards.
    extra: dict = {"max_completion_tokens": task.max_output_tokens, "store": False}
    if profile.low_effort:
        extra["reasoning_effort"] = "low"
    return vision.chat_request(f"{BASE}/chat/completions", permit, task, profile, extra)


vision.register(
    Provider.OPENAI,
    vision.VisionAdapter(profile=_profile, request=_request, answer=vision.chat_answer),
)


def _chat_request(permit: Permit, task: chat.ChatTask, profile: vision.Profile) -> vision.Request:
    extra: dict = {"max_completion_tokens": chat.output_tokens(task, profile), "store": False}
    if profile.low_effort:
        extra["reasoning_effort"] = "low"
    return chat.chat_request(f"{BASE}/chat/completions", permit, task, profile, extra)


chat.register(
    Provider.OPENAI,
    chat.ChatAdapter(profile=_profile, request=_chat_request, delta=chat.chat_delta),
)


speech.register(
    Provider.OPENAI,
    speech.SpeechAdapter(
        hear=lambda permit, task: speech.form_upload(f"{BASE}/audio/transcriptions", permit, task),
        heard=speech.heard_text,
    ),
)
