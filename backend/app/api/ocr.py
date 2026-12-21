"""A workspace's OCR model and this month's page allowance. Admins only.

The model must be one a saved key lists as able to read images, from OpenAI, Gemini or
OpenRouter. Gemini also needs the admin to confirm the key is on a paid tier, because Google
may use free-tier content to improve its products.
"""

from datetime import date
from typing import Annotated

from fastapi import APIRouter
from pydantic import BaseModel, StringConstraints
from sqlalchemy import select

from app.api.deps import AdminDep
from app.core.errors import fail
from app.db.models import OcrSettings, Provider, ProviderKey
from app.ingestion.ocr_plan import month_usage, reads_images, this_month
from app.providers import OCR_PROVIDERS, Capability, ProviderError
from app.providers.gate import check_outside, current_workspace

router = APIRouter(prefix="/api/workspaces/{workspace_id}/ocr", tags=["ocr"])


class OcrIn(BaseModel):
    provider: Provider
    model: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    # Gemini only: the admin confirms the key is not on the free tier.
    paid_tier_confirmed: bool = False


class Choice(BaseModel):
    provider: Provider
    models: list[str]


class OcrOut(BaseModel):
    provider: Provider | None
    model: str | None
    paid_tier_confirmed: bool
    choices: list[Choice]
    month: date
    month_cap: int
    month_reserved: int
    month_used: int


@router.get("")
async def read_ocr(access: AdminDep) -> OcrOut:
    chosen = await access.session.scalar(select(OcrSettings))
    workspace = await current_workspace(access.session)
    choices = []
    for key in await access.session.scalars(select(ProviderKey).order_by(ProviderKey.provider)):
        provider = Provider(key.provider)
        try:
            check_outside(workspace, provider)
        except ProviderError:
            continue
        models = [
            m["id"] for m in key.models if Capability.VISION.value in m.get("capabilities", [])
        ]
        if provider in OCR_PROVIDERS and models:
            choices.append(Choice(provider=provider, models=models))
    month = this_month()
    reserved, used = await month_usage(access.session, month)
    return OcrOut(
        provider=chosen.provider if chosen else None,
        model=chosen.model if chosen else None,
        paid_tier_confirmed=bool(chosen and chosen.paid_tier_confirmed),
        choices=choices,
        month=month,
        month_cap=workspace.ocr_pages_per_month,
        month_reserved=reserved,
        month_used=used,
    )


@router.put("")
async def choose_ocr(body: OcrIn, access: AdminDep) -> OcrOut:
    if body.provider not in OCR_PROVIDERS:
        raise fail(422, "ocr_not_available")
    try:
        check_outside(await current_workspace(access.session), body.provider)
    except ProviderError as error:
        raise fail(403, error.code) from None
    key = await access.session.scalar(
        select(ProviderKey).where(ProviderKey.provider == body.provider.value)
    )
    if key is None:
        raise fail(409, "no_key")
    if not reads_images(key, body.model):
        raise fail(422, "model_cannot_read_images")
    gemini = body.provider is Provider.GEMINI
    if gemini and not body.paid_tier_confirmed:
        raise fail(422, "gemini_paid_tier_required")
    chosen = await access.session.scalar(select(OcrSettings))
    if chosen is None:
        chosen = OcrSettings(workspace_id=access.workspace_id)
        access.session.add(chosen)
    chosen.provider, chosen.model = body.provider.value, body.model
    chosen.paid_tier_confirmed = gemini and body.paid_tier_confirmed
    await access.session.flush()
    access.audit("ocr_settings.saved", chosen.id)
    if chosen.paid_tier_confirmed:
        access.audit("ocr_settings.gemini_paid_tier_confirmed", chosen.id)
    await access.session.commit()
    return await read_ocr(access)
