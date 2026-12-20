"""OpenRouter. Its model list is public, so the key is checked on its own endpoint first."""

from app.core.safe_http import SafeClient
from app.providers.base import Capability, Discovery, discovery, get_json, items, strings

BASE = "https://openrouter.ai/api/v1"


def _capabilities(model: dict) -> set[Capability]:
    architecture = model.get("architecture")
    if not isinstance(architecture, dict):
        return set()
    takes = strings(architecture.get("input_modalities"))
    gives = strings(architecture.get("output_modalities"))
    found = set()
    if "text" in takes and "text" in gives:
        found.add(Capability.LLM)
    if "speech" in gives:
        found.add(Capability.TTS)
    if "transcription" in gives:
        found.add(Capability.STT)
    return found


async def discover(client: SafeClient, api_key: str, endpoint: str | None) -> Discovery:
    headers = {"Authorization": f"Bearer {api_key}"}
    await get_json(client, f"{BASE}/key", headers)
    # Without this, speech and transcription models are left out.
    data = await get_json(client, f"{BASE}/models", headers, {"output_modalities": "all"})
    models = items(data, "data")
    return discovery(
        [(m.get("id"), _capabilities(m)) for m in models],
        [voice for m in models for voice in strings(m.get("supported_voices"))],
        api_key,
    )
