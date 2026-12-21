"""Provider adapters: model and voice lists, and reading images for OCR.

Every call takes a `Permit` from `app.providers.gate`, so none can skip the workspace's
`strict_local_only` and allowed-provider checks.
"""

from app.db.models import Provider
from app.providers import compatible, gemini, openai, openrouter
from app.providers.base import Capability, Discovery, ProviderError
from app.providers.gate import Permit

ADAPTERS = {
    Provider.OPENAI: openai.discover,
    Provider.GEMINI: gemini.discover,
    Provider.OPENROUTER: openrouter.discover,
    Provider.COMPATIBLE: compatible.discover,
}
# The providers OCR may use. `compatible` is for self-hosted language models only.
OCR_PROVIDERS = (Provider.OPENAI, Provider.GEMINI, Provider.OPENROUTER)

__all__ = ["ADAPTERS", "OCR_PROVIDERS", "Capability", "Discovery", "Permit", "ProviderError"]
