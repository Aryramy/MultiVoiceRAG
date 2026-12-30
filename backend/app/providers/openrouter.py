"""OpenRouter. Its model list is public, so the key is checked on its own endpoint first.

Its list says which models take images. Image calls ask for providers that support every
setting sent and that do not keep the data.
"""

import base64
import json

from app.core.safe_http import SafeClient
from app.db.models import Provider
from app.providers import chat, speech, vision
from app.providers.base import Capability, Discovery, discovery, get_json, items, strings
from app.providers.gate import Permit

BASE = "https://openrouter.ai/api/v1"
# Answers and speech are sent with `data_collection: deny`. When no host of a listed model agrees to
# that, OpenRouter answers 404, the same as for a model that is gone.
NO_HOST = "provider_no_private_host"
# Reasoning models, which take only their default temperature.
REASONING = ("openai/gpt-5", "openai/o1", "openai/o3", "openai/o4", "gemini-3", "thinking", "-r1")


def _capabilities(model: dict) -> set[Capability]:
    architecture = model.get("architecture")
    if not isinstance(architecture, dict):
        return set()
    takes = strings(architecture.get("input_modalities"))
    gives = strings(architecture.get("output_modalities"))
    found = set()
    if "text" in takes and "text" in gives:
        found.add(Capability.LLM)
    if "image" in takes and "text" in gives:
        found.add(Capability.VISION)
    if "speech" in gives:
        found.add(Capability.TTS)
    if "transcription" in gives:
        found.add(Capability.STT)
    return found


async def discover(client: SafeClient, permit: Permit) -> Discovery:
    headers = {"Authorization": f"Bearer {permit.api_key}"}
    await get_json(client, f"{BASE}/key", headers)
    # Without this, speech and transcription models are left out.
    data = await get_json(client, f"{BASE}/models", headers, {"output_modalities": "all"})
    models = items(data, "data")
    return discovery(
        [(m.get("id"), _capabilities(m)) for m in models],
        # Null for a model whose voices OpenRouter does not know. Some of those take none at all.
        {str(m.get("id")): strings(m.get("supported_voices")) for m in models},
        permit.api_key,
    )


def _profile(model: str) -> vision.Profile:
    if any(marker in model.lower() for marker in REASONING):
        return vision.Profile(temperature_zero=False, low_effort=True)
    return vision.Profile(temperature_zero=True, low_effort=False)


def _request(permit: Permit, task: vision.ImageTask, profile: vision.Profile) -> vision.Request:
    extra: dict = {
        "max_tokens": task.max_output_tokens,
        "provider": {"require_parameters": True, "data_collection": "deny"},
    }
    if profile.low_effort:
        extra["reasoning"] = {"effort": "low", "exclude": True}
    return vision.chat_request(f"{BASE}/chat/completions", permit, task, profile, extra)


vision.register(
    Provider.OPENROUTER,
    vision.VisionAdapter(profile=_profile, request=_request, answer=vision.chat_answer),
)


def _chat_request(permit: Permit, task: chat.ChatTask, profile: vision.Profile) -> vision.Request:
    extra: dict = {
        "max_tokens": chat.output_tokens(task, profile),
        "provider": {"require_parameters": True, "data_collection": "deny"},
    }
    if profile.low_effort:
        extra["reasoning"] = {"effort": "low", "exclude": True}
    return chat.chat_request(f"{BASE}/chat/completions", permit, task, profile, extra)


chat.register(
    Provider.OPENROUTER,
    chat.ChatAdapter(
        profile=_profile, request=_chat_request, delta=chat.chat_delta, missing=NO_HOST
    ),
)


def _hear(permit: Permit, task: speech.HearTask) -> speech.Upload:
    payload = {
        "model": task.model,
        "input_audio": {
            "data": base64.b64encode(speech.wav(task.pcm)).decode(),
            "format": "wav",
        },
        "provider": {"data_collection": "deny"},
    }
    headers = {
        "Authorization": f"Bearer {permit.api_key}",
        "Content-Type": "application/json",
    }
    return speech.Upload(f"{BASE}/audio/transcriptions", headers, json.dumps(payload).encode())


def _speak(permit: Permit, task: speech.SpeakTask) -> speech.SpeakRequest:
    # `stream`: the other delivery mode stores the audio at OpenRouter.
    extra = {"output_delivery": "stream", "provider": {"data_collection": "deny"}}
    return speech.speech_request(f"{BASE}/audio/speech", permit, task, extra)


speech.register(
    Provider.OPENROUTER,
    speech.SpeechAdapter(hear=_hear, heard=speech.heard_text, speak=_speak, missing=NO_HOST),
)
