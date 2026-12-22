"""The admin's choice of speech models. Voice stays off until both kinds are chosen."""

from typing import Annotated

from fastapi import APIRouter
from pydantic import BaseModel, StringConstraints
from sqlalchemy import select

from app.api.deps import Access, AdminDep
from app.core.errors import fail
from app.db.models import Provider, ProviderKey, VoiceSettings
from app.providers import Capability, ProviderError
from app.providers.gate import check_outside, current_workspace
from app.providers.speech import usable

router = APIRouter(prefix="/api/workspaces/{workspace_id}/voice", tags=["voice"])

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class VoiceSettingsIn(BaseModel):
    stt_provider: Provider | None = None
    stt_model: Name | None = None
    tts_provider: Provider | None = None
    tts_model: Name | None = None
    tts_voice: Name | None = None
    paid_tier_confirmed: bool = False


class VoiceChoice(BaseModel):
    provider: Provider
    stt_models: list[str]
    tts_models: list[str]
    # Empty when the provider lists none: the admin types the name.
    voices: list[str]


class VoiceSettingsOut(VoiceSettingsIn):
    choices: list[VoiceChoice]


def _speech_models(key: ProviderKey, capability: Capability) -> list[str]:
    return [
        m["id"]
        for m in key.models
        if capability.value in m.get("capabilities", [])
        and usable(Provider(key.provider), m["id"], capability)
    ]


@router.get("/settings")
async def read_settings(access: AdminDep) -> VoiceSettingsOut:
    chosen = await access.session.scalar(select(VoiceSettings)) or VoiceSettings()
    workspace = await current_workspace(access.session)
    choices = []
    for key in await access.session.scalars(select(ProviderKey).order_by(ProviderKey.provider)):
        provider = Provider(key.provider)
        try:
            check_outside(workspace, provider)
        except ProviderError:
            continue
        hears, speaks = (_speech_models(key, c) for c in (Capability.STT, Capability.TTS))
        if hears or speaks:
            choices.append(
                VoiceChoice(
                    provider=provider,
                    stt_models=hears,
                    tts_models=speaks,
                    voices=key.voices if speaks else [],
                )
            )
    return VoiceSettingsOut(
        stt_provider=chosen.stt_provider,
        stt_model=chosen.stt_model,
        tts_provider=chosen.tts_provider,
        tts_model=chosen.tts_model,
        tts_voice=chosen.tts_voice,
        paid_tier_confirmed=bool(chosen.paid_tier_confirmed),
        choices=choices,
    )


async def _check(
    access: Access, provider: Provider, model: str, capability: Capability
) -> ProviderKey:
    try:
        check_outside(await current_workspace(access.session), provider)
    except ProviderError as error:
        raise fail(403, error.code) from None
    key = await access.session.scalar(
        select(ProviderKey).where(ProviderKey.provider == provider.value)
    )
    if key is None:
        raise fail(409, "no_key")
    if model not in _speech_models(key, capability):
        raise fail(422, "model_not_for_speech")
    return key


@router.put("/settings")
async def save_settings(body: VoiceSettingsIn, access: AdminDep) -> VoiceSettingsOut:
    hearing = (body.stt_provider, body.stt_model)
    speaking = (body.tts_provider, body.tts_model, body.tts_voice)
    if any(any(half) and not all(half) for half in (hearing, speaking)):
        raise fail(422, "invalid_input")
    if body.stt_provider is not None:
        await _check(access, body.stt_provider, body.stt_model, Capability.STT)
    if body.tts_provider is not None:
        key = await _check(access, body.tts_provider, body.tts_model, Capability.TTS)
        if (key.voices and body.tts_voice not in key.voices) or not body.tts_voice.isprintable():
            raise fail(422, "voice_not_available")
    gemini = Provider.GEMINI in (body.stt_provider, body.tts_provider)
    if gemini and not body.paid_tier_confirmed:
        raise fail(422, "gemini_paid_tier_required")

    chosen = await access.session.scalar(select(VoiceSettings))
    if chosen is None:
        chosen = VoiceSettings(workspace_id=access.workspace_id)
        access.session.add(chosen)
    chosen.stt_provider = body.stt_provider.value if body.stt_provider else None
    chosen.stt_model = body.stt_model
    chosen.tts_provider = body.tts_provider.value if body.tts_provider else None
    chosen.tts_model = body.tts_model
    chosen.tts_voice = body.tts_voice
    chosen.paid_tier_confirmed = gemini
    await access.session.flush()
    access.audit("voice_settings.saved", chosen.id)
    if gemini:
        access.audit("voice_settings.gemini_paid_tier_confirmed", chosen.id)
    await access.session.commit()
    return await read_settings(access)
