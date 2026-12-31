"""A workspace's provider keys. Admins only. A saved key is never sent back."""

import logging
import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter
from pydantic import BaseModel, SecretStr, StringConstraints
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.deps import Access, AdminDep, Services, ServicesDep
from app.core.errors import fail
from app.core.safe_http import UnsafeEndpoint, check_url
from app.core.secrets_context import provider_key_context
from app.db.models import Provider, ProviderKey, Workspace, now_utc
from app.providers import ADAPTERS, Capability, Discovery, Permit, ProviderError
from app.providers.gate import current_workspace, new_key_permit, stored_key_permit
from app.providers.speech import usable

router = APIRouter(prefix="/api/workspaces/{workspace_id}/providers", tags=["providers"])
log = logging.getLogger(__name__)
GATE_CODES = {"strict_local_only", "provider_not_allowed"}
# Everything voice needs. Reading images is extra.
VOICE = {Capability.LLM, Capability.STT, Capability.TTS}


class KeyIn(BaseModel):
    api_key: SecretStr
    endpoint: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


class ModelOut(BaseModel):
    id: str
    capabilities: list[Capability]


class KeyOut(BaseModel):
    provider: Provider
    endpoint: str | None
    masked_key: str
    allowed: bool
    capabilities: list[Capability]
    models: list[ModelOut]
    voices: list[str]
    checked_at: datetime
    error: str | None


class Features(BaseModel):
    llm: bool
    stt: bool
    tts: bool
    chat: bool
    voice: bool


class ProvidersOut(BaseModel):
    allowed: list[Provider]
    keys: list[KeyOut]
    features: Features


async def _allowed(access: Access) -> list[Provider]:
    chosen = await access.session.scalar(select(Workspace.allowed_providers))
    return [p for p in Provider if chosen is None or p.value in chosen]


def _models(key: ProviderKey) -> list[dict]:
    """Without speech this product cannot use, which a list saved earlier may still claim."""
    provider = Provider(key.provider)
    kept = [
        {
            "id": m["id"],
            "capabilities": [
                c for c in m["capabilities"] if usable(provider, m["id"], Capability(c))
            ],
        }
        for m in key.models
    ]
    return [m for m in kept if m["capabilities"]]


def _key_out(key: ProviderKey, allowed: list[Provider]) -> KeyOut:
    models = _models(key)
    speaks = any(Capability.TTS.value in m["capabilities"] for m in models)
    return KeyOut(
        provider=key.provider,
        endpoint=key.endpoint,
        masked_key=f"••••{key.hint}",
        allowed=key.provider in allowed,
        capabilities=sorted({c for model in models for c in model["capabilities"]}),
        models=models,
        voices=key.voices if speaks else [],
        checked_at=key.checked_at,
        error=key.check_error,
    )


async def _find(access: Access, provider: Provider) -> ProviderKey | None:
    return await access.session.scalar(
        select(ProviderKey).where(ProviderKey.provider == provider.value)
    )


async def _require_allowed(access: Access, provider: Provider) -> list[Provider]:
    allowed = await _allowed(access)
    if provider not in allowed:
        raise fail(403, "provider_not_allowed")
    return allowed


async def _discover(services: Services, permit: Permit) -> Discovery:
    try:
        return await ADAPTERS[permit.provider](services.http, permit)
    except ProviderError as error:
        log.info(
            "Provider check failed: %s status=%s %s",
            permit.provider.value,
            error.status,
            error.code,
        )
        raise


def _refused(error: ProviderError) -> Exception:
    """The gate's answer, for a provider this workspace may not use."""
    return fail(403 if error.code in GATE_CODES else 409, error.code)


@router.get("")
async def list_keys(access: AdminDep, services: ServicesDep) -> ProvidersOut:
    allowed = await _allowed(access)
    rows = await access.session.scalars(select(ProviderKey).order_by(ProviderKey.provider))
    keys = [_key_out(key, allowed) for key in rows]
    working = {c for key in keys if key.allowed and not key.error for c in key.capabilities}
    if services.settings.local_speaker:
        # No key is needed for it.
        working.add(Capability.TTS)
    features = Features(
        llm=Capability.LLM in working,
        stt=Capability.STT in working,
        tts=Capability.TTS in working,
        chat=Capability.LLM in working,
        voice=VOICE <= working,
    )
    return ProvidersOut(allowed=allowed, keys=keys, features=features)


@router.put("/{provider}")
async def save_key(
    provider: Provider, body: KeyIn, access: AdminDep, services: ServicesDep
) -> KeyOut:
    """Test first, save only if it works. A new address always needs the key typed again."""
    await _require_allowed(access, provider)
    api_key = body.api_key.get_secret_value().strip()
    if not 8 <= len(api_key) <= 500 or not _printable(api_key):
        raise fail(422, "invalid_key")
    endpoint = None
    if provider is Provider.COMPATIBLE:
        if not body.endpoint:
            raise fail(422, "endpoint_invalid")
        try:
            endpoint = str(check_url(body.endpoint)).rstrip("/")
        except UnsafeEndpoint as error:
            raise fail(422, error.code) from None
    elif body.endpoint:
        raise fail(422, "endpoint_invalid")

    try:
        workspace = await current_workspace(access.session)
        permit = new_key_permit(workspace, provider, api_key, endpoint)
    except ProviderError as error:
        raise _refused(error) from None
    # Do not hold a database transaction while waiting for the provider.
    await access.session.commit()
    try:
        found = await _discover(services, permit)
    except ProviderError as error:
        raise fail(422, error.code) from None

    allowed = await _require_allowed(access, provider)
    key = await _find(access, provider)
    action = "provider_key.replaced" if key else "provider_key.saved"
    if key is None:
        key = ProviderKey(
            id=uuid.uuid4(), workspace_id=access.workspace_id, provider=provider.value
        )
        access.session.add(key)
    key.endpoint = endpoint
    key.secret = services.box.encrypt(api_key, provider_key_context(access.workspace_id, key.id))
    key.key_version = services.box.version
    # Short keys show nothing, so the mask never gives away much of them.
    key.hint = api_key[-4:] if len(api_key) >= 16 else ""
    _record(key, found)
    access.audit(action, key.id)
    try:
        await access.session.commit()
    except IntegrityError:
        # Two saves at once. The error text holds only encrypted values.
        raise fail(409, "try_again") from None
    return _key_out(key, allowed)


@router.post("/{provider}/test")
async def test_key(provider: Provider, access: AdminDep, services: ServicesDep) -> KeyOut:
    allowed = await _require_allowed(access, provider)
    if await _find(access, provider) is None:
        raise fail(404, "not_found")
    try:
        permit = await stored_key_permit(access.session, services.box, provider)
    except ProviderError as error:
        raise _refused(error) from None

    await access.session.commit()
    try:
        found, error_code = await _discover(services, permit), None
    except ProviderError as error:
        found, error_code = None, error.code

    key = await _find(access, provider)
    if key is None:
        raise fail(404, "not_found")
    if found:
        _record(key, found)
    else:
        key.check_error, key.checked_at = error_code, now_utc()
    access.audit("provider_key.tested", key.id)
    await access.session.commit()
    return _key_out(key, allowed)


@router.delete("/{provider}", status_code=204)
async def remove_key(provider: Provider, access: AdminDep) -> None:
    """Allowed even for a provider that is no longer permitted."""
    key = await _find(access, provider)
    if key is None:
        raise fail(404, "not_found")
    access.audit("provider_key.removed", key.id)
    await access.session.delete(key)
    await access.session.commit()


def _record(key: ProviderKey, found: Discovery) -> None:
    key.models, key.voices = found.models, found.voices
    key.check_error, key.checked_at = None, now_utc()


def _printable(value: str) -> bool:
    """Anything else would fail inside the HTTP library, whose errors repeat the header."""
    return all("!" <= char <= "~" for char in value)
