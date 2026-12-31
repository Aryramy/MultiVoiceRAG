"""The admin's choice of speech models, and members' voice sessions. Voice stays off until both
kinds of model are chosen."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter
from pydantic import BaseModel, StringConstraints
from sqlalchemy import select

from app.api.deps import Access, AdminDep, MemberDep, ServicesDep
from app.core.errors import fail
from app.db.models import Provider, ProviderKey, VoiceSettings
from app.providers import Capability, ProviderError
from app.providers.base import published_voices
from app.providers.gate import check_outside, current_workspace
from app.providers.speech import usable
from app.rag.answering import ConversationNotFound, own_conversation
from app.voice.sessions import VoiceBusy, room_token
from app.voice.speech import chosen_voice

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
    # For each speaking model, only its own. Empty when the provider publishes none: the admin may
    # type a name or leave it out. None when the key must be tested again to know them.
    voices: dict[str, list[str] | None]


class VoiceSettingsOut(VoiceSettingsIn):
    # This server speaks for every workspace: the speaking model above waits, unused.
    local_speaker: bool
    choices: list[VoiceChoice]


def _speech_models(key: ProviderKey, capability: Capability) -> list[str]:
    return [
        m["id"]
        for m in key.models
        if capability.value in m.get("capabilities", [])
        and usable(Provider(key.provider), m["id"], capability)
    ]


@router.get("/settings")
async def read_settings(access: AdminDep, services: ServicesDep) -> VoiceSettingsOut:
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
                    voices={m: published_voices(key.models, key.voices, m) for m in speaks},
                )
            )
    return VoiceSettingsOut(
        stt_provider=chosen.stt_provider,
        stt_model=chosen.stt_model,
        tts_provider=chosen.tts_provider,
        tts_model=chosen.tts_model,
        tts_voice=chosen.tts_voice,
        paid_tier_confirmed=bool(chosen.paid_tier_confirmed),
        local_speaker=services.settings.local_speaker,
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
async def save_settings(
    body: VoiceSettingsIn, access: AdminDep, services: ServicesDep
) -> VoiceSettingsOut:
    local = services.settings.local_speaker
    if local:
        # The page does not show who speaks then, so nothing about it may stop the admin.
        body = body.model_copy(update={"tts_provider": None, "tts_model": None, "tts_voice": None})
    hearing = (body.stt_provider, body.stt_model)
    speaking = (body.tts_provider, body.tts_model)
    if any(any(half) and not all(half) for half in (hearing, speaking)):
        raise fail(422, "invalid_input")
    if body.tts_voice and not body.tts_provider:
        raise fail(422, "invalid_input")
    if body.stt_provider is not None:
        await _check(access, body.stt_provider, body.stt_model, Capability.STT)
    if body.tts_provider is not None:
        key = await _check(access, body.tts_provider, body.tts_model, Capability.TTS)
        voices = published_voices(key.models, key.voices, body.tts_model)
        if voices is None:
            raise fail(422, "voices_outdated")
        if voices and not body.tts_voice:
            raise fail(422, "invalid_input")
        if body.tts_voice and (
            (voices and body.tts_voice not in voices) or not body.tts_voice.isprintable()
        ):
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
    if local:
        # What was saved about it stays as it was, for when it is used again.
        kept = chosen.tts_provider == Provider.GEMINI.value and bool(chosen.paid_tier_confirmed)
        chosen.paid_tier_confirmed = gemini or kept
    else:
        chosen.tts_provider = body.tts_provider.value if body.tts_provider else None
        chosen.tts_model = body.tts_model
        chosen.tts_voice = body.tts_voice
        chosen.paid_tier_confirmed = gemini
    await access.session.flush()
    access.audit("voice_settings.saved", chosen.id)
    if gemini:
        access.audit("voice_settings.gemini_paid_tier_confirmed", chosen.id)
    await access.session.commit()
    return await read_settings(access, services)


# Sessions


class SessionIn(BaseModel):
    conversation_id: uuid.UUID | None = None
    # The screen's language, for a reply to a question with no letters in it.
    language: Literal["en", "ar"] = "en"


class SessionOut(BaseModel):
    id: uuid.UUID
    # Where to join, and the token for this session's room. It must be used soon.
    url: str
    token: str


@router.post("/sessions", status_code=201)
async def start_session(body: SessionIn, access: MemberDep, services: ServicesDep) -> SessionOut:
    """Opens a room and asks for a worker. Ends the session this member had before."""
    try:
        await chosen_voice(access.session, services.settings.local_speaker)
        if body.conversation_id is not None:
            await own_conversation(access.session, access.user_id, body.conversation_id)
    except ProviderError as error:
        raise fail(409, error.code) from None
    except ConversationNotFound:
        raise fail(404, "not_found") from None
    # Ends the read, so SQLite lets the session be written.
    await access.session.commit()
    try:
        session_id = await services.voice_sessions.start(
            access.workspace_id, access.user_id, body.language, body.conversation_id
        )
    except VoiceBusy:
        raise fail(409, "voice_busy") from None
    return SessionOut(
        id=session_id,
        url=services.settings.livekit_url,
        token=room_token(services.settings, session_id, "member"),
    )


@router.delete("/sessions/{session_id}", status_code=204)
async def end_session(session_id: uuid.UUID, access: MemberDep, services: ServicesDep) -> None:
    await access.session.commit()
    if not await services.voice_sessions.end(access.workspace_id, session_id, access.user_id):
        raise fail(404, "not_found")
