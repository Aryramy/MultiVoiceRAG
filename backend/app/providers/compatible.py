"""Any server that speaks the OpenAI API, at an address the admin supplies."""

from app.core.safe_http import SafeClient
from app.providers.base import (
    Discovery,
    ProviderError,
    capabilities_from_name,
    discovery,
    get_json,
    items,
)


async def discover(client: SafeClient, api_key: str, endpoint: str | None) -> Discovery:
    if not endpoint:
        raise ProviderError("endpoint_invalid")
    data = await get_json(
        client, f"{endpoint.rstrip('/')}/models", {"Authorization": f"Bearer {api_key}"}
    )
    return discovery(
        [(m.get("id"), capabilities_from_name(str(m.get("id")))) for m in items(data, "data")],
        [],
        api_key,
    )
