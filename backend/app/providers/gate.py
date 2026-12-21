"""The one door to outside AI providers.

Every function that calls a provider takes a `Permit`, and only this module can make one. A
permit is made only after checking the workspace's `strict_local_only` and its allowed
providers, so no call can skip those checks. Language, speech, embedding and OCR calls, and key
tests, all come through here.

`strict_local_only` leaves only `compatible`: a self-hosted open-source model server.
"""

import uuid
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import SecretBox
from app.core.secrets_context import provider_key_context
from app.db.models import Provider, ProviderKey, Workspace
from app.providers.base import ProviderError

LOCAL_PROVIDERS = frozenset({Provider.COMPATIBLE})
_TOKEN = object()


@dataclass(frozen=True)
class Permit:
    """Leave to the gate: made any other way, it raises."""

    workspace_id: uuid.UUID
    provider: Provider
    api_key: str = field(repr=False)
    endpoint: str | None
    _token: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._token is not _TOKEN:
            raise TypeError("Only app.providers.gate may make a permit")


def check_outside(workspace: Workspace, provider: Provider) -> None:
    """May this workspace send anything to this provider? Raises ProviderError."""
    if workspace.strict_local_only and provider not in LOCAL_PROVIDERS:
        raise ProviderError("strict_local_only")
    allowed = workspace.allowed_providers
    if allowed is not None and provider.value not in allowed:
        raise ProviderError("provider_not_allowed")


async def current_workspace(session: AsyncSession) -> Workspace:
    """The session's own workspace. Its scope already hides every other one."""
    workspace = await session.scalar(select(Workspace))
    if workspace is None:
        raise ProviderError("not_found")
    return workspace


def new_key_permit(
    workspace: Workspace, provider: Provider, api_key: str, endpoint: str | None
) -> Permit:
    """For a key that is being tested before it is saved."""
    check_outside(workspace, provider)
    return Permit(workspace.id, provider, api_key, endpoint, _TOKEN)


async def stored_key_permit(session: AsyncSession, box: SecretBox, provider: Provider) -> Permit:
    """Checks the workspace, then decrypts its saved key for this provider. Ends no transaction;
    the caller commits before waiting on the provider."""
    workspace = await current_workspace(session)
    check_outside(workspace, provider)
    key = await session.scalar(select(ProviderKey).where(ProviderKey.provider == provider.value))
    if key is None:
        raise ProviderError("no_key")
    try:
        api_key = box.decrypt(key.secret, provider_key_context(workspace.id, key.id))
    except Exception:
        raise ProviderError("key_unreadable") from None
    return Permit(workspace.id, provider, api_key, key.endpoint, _TOKEN)
