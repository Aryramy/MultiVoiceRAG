"""Google Gemini. The key goes in a header, never in the address, which may be logged.

Its Gemini text models also accept audio, so they are marked for speech-to-text.
"""

from app.core.safe_http import SafeClient
from app.providers.base import (
    Capability,
    Discovery,
    ProviderError,
    discovery,
    get_json,
    items,
    strings,
)

BASE = "https://generativelanguage.googleapis.com/v1beta"
MAX_PAGES = 10
VOICES = (
    "Achernar Achird Algenib Algieba Alnilam Aoede Autonoe Callirrhoe Charon Despina "
    "Enceladus Erinome Fenrir Gacrux Iapetus Kore Laomedeia Leda Orus Puck Pulcherrima "
    "Rasalgethi Sadachbia Sadaltager Schedar Sulafat Umbriel Vindemiatrix Zephyr Zubenelgenubi"
).split()


# The list does not say what a model is for, and these all claim to generate content.
# Pictures, music, video, robots and agents: nothing this product can use.
OTHER_PURPOSES = (
    "live image banana embed lyria omni robotics computer-use deep-research antigravity"
).split()


def _capabilities(name: str, methods: list[str]) -> set[Capability]:
    if any(word in name for word in OTHER_PURPOSES) or "generateContent" not in methods:
        return set()
    if "transcribe" in name:
        return {Capability.STT}
    if "tts" in name:
        return {Capability.TTS}
    if name.startswith("gemini-"):
        return {Capability.LLM, Capability.STT}
    return {Capability.LLM}


async def discover(client: SafeClient, api_key: str, endpoint: str | None) -> Discovery:
    models: list[tuple[str, set[Capability]]] = []
    params = {"pageSize": "1000"}
    for _ in range(MAX_PAGES):
        # A wrong key is answered with 400 here.
        data = await get_json(
            client,
            f"{BASE}/models",
            {"x-goog-api-key": api_key},
            params,
            rejected=(400, 401, 403),
        )
        for model in items(data, "models"):
            name = str(model.get("name", "")).removeprefix("models/")
            methods = strings(model.get("supportedGenerationMethods"))
            models.append((name, _capabilities(name, methods)))
        token = data.get("nextPageToken")
        if not isinstance(token, str) or not token:
            speaks = any(Capability.TTS in capabilities for _, capabilities in models)
            return discovery(models, VOICES if speaks else [], api_key)
        params = {"pageSize": "1000", "pageToken": token}
    raise ProviderError("provider_error")
