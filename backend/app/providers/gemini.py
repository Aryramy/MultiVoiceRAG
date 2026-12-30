"""Google Gemini. The key goes in a header, never in the address, which may be logged.

Its Gemini text models accept images, so they are marked as able to read them. They accept audio
too, but only the dedicated transcription models are used to hear: a general model can answer a
spoken question instead of writing it down.

Google may use free-tier content to improve its products, so OCR, answers and speech with Gemini
need an admin to confirm the key is on a paid tier (see app.ingestion.ocr_plan, app.api.chat and
app.api.voice).
"""

import base64
import json
import re

from app.core.safe_http import SafeClient
from app.db.models import Provider
from app.providers import chat, judge, speech, vision
from app.providers.base import (
    Capability,
    Discovery,
    ProviderError,
    discovery,
    get_json,
    items,
    stream_error,
    strings,
)
from app.providers.gate import Permit

BASE = "https://generativelanguage.googleapis.com/v1beta"
MAX_PAGES = 10
VOICES = (
    "Achernar Achird Algenib Algieba Alnilam Aoede Autonoe Callirrhoe Charon Despina "
    "Enceladus Erinome Fenrir Gacrux Iapetus Kore Laomedeia Leda Orus Puck Pulcherrima "
    "Rasalgethi Sadachbia Sadaltager Schedar Sulafat Umbriel Vindemiatrix Zephyr Zubenelgenubi"
).split()
# Low effort for models that think: a level from 3 on, a token budget before that.
THINKING_BUDGET = 512
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")
FAMILY = re.compile(r"gemini-(\d+)(?:\.(\d+))?")
KEY_WORDS = ("api key not valid", "api_key_invalid")


# The list does not say what a model is for, and these all claim to generate content.
# Pictures, music, video, robots and agents: nothing this product can use.
OTHER_PURPOSES = (
    "live image banana embed lyria omni robotics computer-use deep-research antigravity"
).split()


def _capabilities(name: str, methods: list[str]) -> set[Capability]:
    if any(word in name for word in OTHER_PURPOSES):
        return set()
    # Speech models are called through another endpoint, so their methods do not matter.
    if "transcribe" in name:
        return {Capability.STT}
    if "tts" in name:
        return {Capability.TTS}
    if "generateContent" not in methods:
        return set()
    if name.startswith("gemini-"):
        return {Capability.LLM, Capability.VISION}
    return {Capability.LLM}


async def discover(client: SafeClient, permit: Permit) -> Discovery:
    models: list[tuple[str, set[Capability]]] = []
    params = {"pageSize": "1000"}
    for _ in range(MAX_PAGES):
        # A wrong key is answered with 400 here.
        data = await get_json(
            client,
            f"{BASE}/models",
            {"x-goog-api-key": permit.api_key},
            params,
            rejected=(400, 401, 403),
        )
        for model in items(data, "models"):
            name = str(model.get("name", "")).removeprefix("models/")
            methods = strings(model.get("supportedGenerationMethods"))
            models.append((name, _capabilities(name, methods)))
        token = data.get("nextPageToken")
        if not isinstance(token, str) or not token:
            # The list names no voices. All its speaking models share these.
            return discovery(models, {name: VOICES for name, _ in models}, permit.api_key)
        params = {"pageSize": "1000", "pageToken": token}
    raise ProviderError("provider_error")


def _version(model: str) -> tuple[int, int]:
    found = FAMILY.match(model)
    return (int(found.group(1)), int(found.group(2) or 0)) if found else (0, 0)


def _profile(model: str) -> vision.Profile:
    # Google recommends the default temperature from Gemini 3 on.
    version = _version(model)
    if version >= (3, 0):
        return vision.Profile(temperature_zero=False, low_effort=True)
    return vision.Profile(temperature_zero=True, low_effort=version >= (2, 5))


def _schema(schema: dict) -> dict:
    """The JSON Schema subset Gemini takes, with the fields in a fixed order."""
    fields = schema["properties"]
    return {
        "type": "OBJECT",
        "properties": {
            name: {"type": "STRING", **({"enum": rule["enum"]} if "enum" in rule else {})}
            for name, rule in fields.items()
        },
        "required": list(fields),
        "propertyOrdering": list(fields),
    }


def _request(permit: Permit, task: vision.ImageTask, profile: vision.Profile) -> vision.Request:
    if not MODEL_NAME.fullmatch(task.model):
        raise ProviderError("model_not_found")
    config: dict = {
        "responseMimeType": "application/json",
        "responseSchema": _schema(task.schema),
        "maxOutputTokens": task.max_output_tokens,
        "candidateCount": 1,
    }
    if profile.temperature_zero:
        config["temperature"] = 0
    if profile.low_effort:
        config["thinkingConfig"] = (
            {"thinkingLevel": "low"}
            if _version(task.model) >= (3, 0)
            else {"thinkingBudget": THINKING_BUDGET}
        )
    payload = {
        "systemInstruction": {"parts": [{"text": task.system}]},
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"text": task.instruction},
                    {"inlineData": {"mimeType": "image/png", "data": task.png_base64}},
                ],
            }
        ],
        "generationConfig": config,
    }
    return vision.Request(
        f"{BASE}/models/{task.model}:generateContent", {"x-goog-api-key": permit.api_key}, payload
    )


def _answer(data: dict) -> tuple[str, str]:
    candidates = data.get("candidates")
    if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
        # No candidate: the request was blocked.
        raise ProviderError("ocr_bad_output")
    candidate = candidates[0]
    if candidate.get("finishReason") != "STOP":
        raise ProviderError("ocr_bad_output")
    content = candidate.get("content")
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list):
        raise ProviderError("ocr_bad_output")
    # Thought summaries are not the answer.
    text = "".join(
        p["text"]
        for p in parts
        if isinstance(p, dict) and isinstance(p.get("text"), str) and not p.get("thought")
    )
    version = data.get("modelVersion")
    return text, version if isinstance(version, str) else ""


vision.register(
    Provider.GEMINI,
    vision.VisionAdapter(
        profile=_profile,
        request=_request,
        answer=_answer,
        key_words=KEY_WORDS,
    ),
)


def _chat_request(permit: Permit, task: chat.ChatTask, profile: vision.Profile) -> vision.Request:
    if not MODEL_NAME.fullmatch(task.model):
        raise ProviderError("model_not_found")
    config: dict = {"maxOutputTokens": chat.output_tokens(task, profile), "candidateCount": 1}
    if profile.temperature_zero:
        config["temperature"] = 0
    if profile.low_effort:
        config["thinkingConfig"] = (
            {"thinkingLevel": "low"}
            if _version(task.model) >= (3, 0)
            else {"thinkingBudget": THINKING_BUDGET}
        )
    payload = {
        "systemInstruction": {"parts": [{"text": task.system}]},
        "contents": [{"role": "user", "parts": [{"text": task.user}]}],
        "generationConfig": config,
    }
    return vision.Request(
        f"{BASE}/models/{task.model}:streamGenerateContent",
        {"x-goog-api-key": permit.api_key},
        payload,
    )


def _chat_delta(event: dict) -> tuple[str, bool]:
    if "error" in event:
        raise stream_error(event)
    feedback = event.get("promptFeedback")
    if isinstance(feedback, dict) and feedback.get("blockReason"):
        raise ProviderError("provider_refused")
    candidates = event.get("candidates")
    if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
        return "", False
    candidate = candidates[0]
    content = candidate.get("content")
    parts = content.get("parts") if isinstance(content, dict) else None
    text = "".join(
        p["text"]
        for p in parts or []
        if isinstance(p, dict) and isinstance(p.get("text"), str) and not p.get("thought")
    )
    reason = candidate.get("finishReason")
    if reason not in (None, "STOP", "MAX_TOKENS"):
        raise ProviderError("provider_refused")
    return text, reason is not None


chat.register(
    Provider.GEMINI,
    chat.ChatAdapter(
        profile=_profile,
        request=_chat_request,
        delta=_chat_delta,
        params={"alt": "sse"},
        key_words=KEY_WORDS,
    ),
)


# How much each measured model thinks before it judges. "low" is the least that 3.8 Flash takes.
JUDGE_THINKING = {"gemini-3.8-flash": "low"}


def _nested(rule: dict) -> dict:
    """Any JSON Schema of ours in the form Gemini takes, with the fields in a fixed order."""
    out: dict = {"type": rule["type"].upper()}
    if "enum" in rule:
        out["enum"] = rule["enum"]
    if "items" in rule:
        out["items"] = _nested(rule["items"])
    if "properties" in rule:
        out["properties"] = {name: _nested(r) for name, r in rule["properties"].items()}
        out["required"] = out["propertyOrdering"] = list(rule["properties"])
    return out


def _judge_request(permit: Permit, task: judge.JudgeTask) -> vision.Request:
    payload = {
        "systemInstruction": {"parts": [{"text": task.system}]},
        "contents": [{"role": "user", "parts": [{"text": task.user}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": _nested(task.schema),
            "maxOutputTokens": task.max_output_tokens,
            "candidateCount": 1,
            "thinkingConfig": {"thinkingLevel": JUDGE_THINKING[task.model]},
        },
    }
    return vision.Request(
        f"{BASE}/models/{task.model}:generateContent", {"x-goog-api-key": permit.api_key}, payload
    )


judge.register(
    Provider.GEMINI,
    judge.JudgeAdapter(
        models=frozenset(JUDGE_THINKING),
        request=_judge_request,
        answer=_answer,
        key_words=KEY_WORDS,
    ),
)


# Speech goes through the Interactions API, which keeps every request unless told not to:
# `store` must stay False.


def _hear(permit: Permit, task: speech.HearTask) -> speech.Upload:
    audio = base64.b64encode(speech.wav(task.pcm)).decode()
    payload = {
        "model": task.model,
        "input": [{"type": "audio", "data": audio, "mime_type": "audio/wav"}],
        "store": False,
    }
    headers = {"x-goog-api-key": permit.api_key, "Content-Type": "application/json"}
    return speech.Upload(f"{BASE}/interactions", headers, json.dumps(payload).encode())


def _heard(data: dict) -> str:
    if data.get("status") not in (None, "completed"):
        raise ProviderError("provider_error")
    steps = data.get("steps")
    if not isinstance(steps, list):
        raise ProviderError("provider_error")
    return "".join(
        part["text"]
        for step in steps
        if isinstance(step, dict) and step.get("type") == "model_output"
        for part in step.get("content") or []
        if isinstance(part, dict) and isinstance(part.get("text"), str)
    )


def _speak(permit: Permit, task: speech.SpeakTask) -> speech.SpeakRequest:
    payload = {
        "model": task.model,
        "input": [{"type": "user_input", "content": [{"type": "text", "text": task.text}]}],
        "response_format": {
            "type": "audio",
            "mime_type": "audio/l16",
            "sample_rate": speech.SPOKEN_RATE,
        },
        "generation_config": {"speech_config": [{"voice": task.voice}]},
        "stream": True,
        "store": False,
    }
    headers = {"x-goog-api-key": permit.api_key}
    return speech.SpeakRequest(f"{BASE}/interactions", headers, payload, _spoken)


def _spoken(event: dict) -> tuple[bytes, bool]:
    kind = event.get("event_type")
    if kind == "error" or "error" in event:
        raise ProviderError("provider_error")
    if kind == "interaction.completed":
        ended = event.get("interaction")
        if isinstance(ended, dict) and ended.get("status") not in (None, "completed"):
            raise ProviderError("provider_error")
        return b"", True
    delta = event.get("delta")
    if kind == "step.delta" and isinstance(delta, dict) and delta.get("type") == "audio":
        return speech.decoded(delta.get("data")), False
    return b"", False


speech.register(
    Provider.GEMINI,
    speech.SpeechAdapter(
        hear=_hear,
        heard=_heard,
        speak=_speak,
        usable=lambda model, capability: capability is not Capability.STT or "transcribe" in model,
        key_words=KEY_WORDS,
    ),
)
