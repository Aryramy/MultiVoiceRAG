"""OpenAI. It has no endpoint that lists voices, so the built-in ones are listed here."""

from app.core.safe_http import SafeClient
from app.providers.base import (
    Capability,
    Discovery,
    capabilities_from_name,
    discovery,
    get_json,
    items,
)

BASE = "https://api.openai.com/v1"
VOICES = ("alloy ash ballad cedar coral echo fable marin nova onyx sage shimmer verse").split()


async def discover(client: SafeClient, api_key: str, endpoint: str | None) -> Discovery:
    data = await get_json(client, f"{BASE}/models", {"Authorization": f"Bearer {api_key}"})
    models = [(m.get("id"), capabilities_from_name(str(m.get("id")))) for m in items(data, "data")]
    speaks = any(Capability.TTS in capabilities for _, capabilities in models)
    return discovery(models, VOICES if speaks else [], api_key)
