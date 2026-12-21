"""Any server that speaks the OpenAI API, at an address the admin supplies.

For self-hosted open-source model servers only. It is the one provider `strict_local_only`
allows, and it is not offered for OCR.
"""

from app.core.safe_http import SafeClient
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
