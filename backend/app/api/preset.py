"""The workspace's one preset: what members see around the chat, and strict grounding.

None of its texts reach a language model, so a preset cannot weaken the answering rules. Strict
grounding may only raise the platform's thresholds (app.rag.pipeline).
"""

from typing import Annotated

from fastapi import APIRouter
from pydantic import BaseModel, StringConstraints
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.deps import AdminDep, MemberDep, Services, ServicesDep
from app.core.errors import fail
from app.db.models import Preset

router = APIRouter(prefix="/api/workspaces/{workspace_id}/preset", tags=["preset"])

MAX_STARTERS = 4


def _text(length: int):
    return Annotated[str, StringConstraints(strip_whitespace=True, max_length=length)]


Name, Welcome, Disclaimer, Starter = _text(60), _text(300), _text(500), _text(200)


class PresetIn(BaseModel):
    name_en: Name = ""
    name_ar: Name = ""
    welcome_en: Welcome = ""
    welcome_ar: Welcome = ""
    disclaimer_en: Disclaimer = ""
    disclaimer_ar: Disclaimer = ""
    starters_en: list[Starter] = []
    starters_ar: list[Starter] = []
    strict: bool = False


class PresetOut(PresetIn):
    # False until strict values are measured for the models in use.
    strict_available: bool


TEXTS = ("name", "welcome", "disclaimer")
ENDINGS = ("en", "ar")


def _strict_available(services: Services) -> bool:
    pipeline = services.pipeline
    return pipeline.embedder.strict is not None and pipeline.verifier.strict is not None


def _out(found: Preset | None, services: Services) -> PresetOut:
    available = _strict_available(services)
    if found is None:
        return PresetOut(strict_available=available)
    texts = {f"{n}_{lang}": getattr(found, f"{n}_{lang}") or "" for n in TEXTS for lang in ENDINGS}
    return PresetOut(
        **texts,
        starters_en=found.starters_en,
        starters_ar=found.starters_ar,
        strict=found.strict,
        strict_available=available,
    )


@router.get("")
async def read_preset(access: MemberDep, services: ServicesDep) -> PresetOut:
    return _out(await access.session.scalar(select(Preset)), services)


@router.put("")
async def save_preset(body: PresetIn, access: AdminDep, services: ServicesDep) -> PresetOut:
    starters = {lang: [s for s in getattr(body, f"starters_{lang}") if s] for lang in ENDINGS}
    if any(len(s) > MAX_STARTERS for s in starters.values()):
        raise fail(422, "too_many_starters")
    # Members use either language, so nothing may exist in only one of them.
    pairs = [(getattr(body, f"{n}_en"), getattr(body, f"{n}_ar")) for n in TEXTS]
    if any(bool(en) != bool(ar) for en, ar in [*pairs, (starters["en"], starters["ar"])]):
        raise fail(422, "both_languages_required")
    if body.strict and not _strict_available(services):
        raise fail(409, "strict_not_available")

    found = await access.session.scalar(select(Preset))
    if found is None:
        found = Preset(workspace_id=access.workspace_id, strict=False)
        access.session.add(found)
    for name in TEXTS:
        for lang in ENDINGS:
            setattr(found, f"{name}_{lang}", getattr(body, f"{name}_{lang}") or None)
    found.starters_en, found.starters_ar = starters["en"], starters["ar"]
    switched = found.strict != body.strict
    found.strict = body.strict
    try:
        await access.session.flush()
    except IntegrityError:
        # Two first saves at once.
        await access.session.rollback()
        raise fail(409, "try_again") from None
    access.audit("preset.saved", found.id)
    if switched:
        access.audit("preset.strict_on" if body.strict else "preset.strict_off", found.id)
    await access.session.commit()
    return _out(found, services)
