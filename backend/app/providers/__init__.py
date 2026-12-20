"""Provider adapters. Phase 2 lists models and voices; later phases generate with them."""

from app.db.models import Provider
from app.providers import compatible, gemini, openai, openrouter
from app.providers.base import Capability, Discovery, ProviderError

ADAPTERS = {
    Provider.OPENAI: openai.discover,
    Provider.GEMINI: gemini.discover,
    Provider.OPENROUTER: openrouter.discover,
    Provider.COMPATIBLE: compatible.discover,
}

__all__ = ["ADAPTERS", "Capability", "Discovery", "ProviderError"]
