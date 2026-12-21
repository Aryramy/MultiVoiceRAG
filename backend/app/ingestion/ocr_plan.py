"""OCR estimate, admin approval and the monthly page allowance.

Pages that need OCR were saved as `skipped`, with the reason in `quality`, when the file was
first read. The estimate counts them, takes off pages already in this workspace's cache, and
compares the rest with what is left of the month's allowance. Approving reserves exactly that
many pages. The worker then turns one reserved page into a used one as each page is saved, and
returns whatever is left when the job ends, however it ends.

These checks look at the chosen provider and model, never at which OCR backend is running.
"""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime

from sqlalchemy import case, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.ocr import PROMPT_VERSION
from app.db.models import (
    DocumentVersion,
    FileKind,
    IngestionJob,
    JobState,
    OcrCache,
    OcrResult,
    OcrSettings,
    OcrUsage,
    Page,
    Provider,
    ProviderKey,
    VersionState,
)
from app.ingestion.quality import NEEDS_OCR
from app.providers import OCR_PROVIDERS, Capability, ProviderError
from app.providers.gate import check_outside, current_workspace

IN_LIST = 500


class OcrBlocked(Exception):
    """`code` is one of ours, safe to show."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class Estimate:
    # Pages still waiting for OCR, and which of them the cache already holds.
    pages: int
    cached: int
    provider: str | None
    model: str | None
    month: date
    month_cap: int
    month_reserved: int
    month_used: int
    blocked: str | None = None
    low_confidence_pages: list[int] = field(default_factory=list)

    @property
    def to_bill(self) -> int:
        return self.pages - self.cached

    @property
    def month_left(self) -> int:
        return max(self.month_cap - self.month_reserved - self.month_used, 0)


def this_month() -> date:
    today = datetime.now(UTC).date()
    return date(today.year, today.month, 1)


def waiting() -> tuple:
    """Pages that need OCR and that OCR has not looked at yet."""
    return (
        Page.source == "skipped",
        Page.quality.in_([q.value for q in NEEDS_OCR]),
        Page.ocr_result.is_(None),
    )


async def waiting_pages(session: AsyncSession, version_id: uuid.UUID) -> list[int]:
    return list(
        await session.scalars(
            select(Page.page_number)
            .where(Page.version_id == version_id, *waiting())
            .order_by(Page.page_number)
        )
    )


async def cached_pages(
    session: AsyncSession, file_sha256: str, pages: list[int], chosen: OcrSettings
) -> set[int]:
    """Only this workspace's cache: another's would reveal that it holds the same file."""
    found: set[int] = set()
    for start in range(0, len(pages), IN_LIST):
        found.update(
            await session.scalars(
                select(OcrCache.page_number).where(
                    OcrCache.file_sha256 == file_sha256,
                    OcrCache.ocr_provider == chosen.provider,
                    OcrCache.ocr_model_version == chosen.model,
                    OcrCache.prompt_version == PROMPT_VERSION,
                    OcrCache.page_number.in_(pages[start : start + IN_LIST]),
                )
            )
        )
    return found


async def check_ocr_allowed(session: AsyncSession) -> OcrSettings:
    """The chosen provider and model, if this workspace may use them now. Raises OcrBlocked."""
    chosen = await session.scalar(select(OcrSettings))
    if chosen is None:
        raise OcrBlocked("ocr_not_set_up")
    provider = Provider(chosen.provider)
    if provider not in OCR_PROVIDERS:
        raise OcrBlocked("ocr_not_available")
    try:
        check_outside(await current_workspace(session), provider)
    except ProviderError as error:
        raise OcrBlocked(error.code) from None
    if provider is Provider.GEMINI and not chosen.paid_tier_confirmed:
        raise OcrBlocked("gemini_paid_tier_required")
    key = await session.scalar(select(ProviderKey).where(ProviderKey.provider == provider.value))
    if key is None:
        raise OcrBlocked("no_key")
    if not reads_images(key, chosen.model):
        raise OcrBlocked("model_cannot_read_images")
    return chosen


def reads_images(key: ProviderKey, model: str) -> bool:
    return any(
        m.get("id") == model and Capability.VISION.value in m.get("capabilities", [])
        for m in key.models
    )


async def month_usage(session: AsyncSession, month: date) -> tuple[int, int]:
    row = (
        await session.execute(
            select(OcrUsage.pages_reserved, OcrUsage.pages_used).where(OcrUsage.month == month)
        )
    ).first()
    return (row.pages_reserved, row.pages_used) if row else (0, 0)


async def estimate(session: AsyncSession, version: DocumentVersion) -> Estimate:
    pages = await waiting_pages(session, version.id)
    chosen = await session.scalar(select(OcrSettings))
    blocked = None
    if version.kind != FileKind.PDF.value:
        # Only PDF pages can be drawn as images. The admin may publish without them.
        blocked = "ocr_not_possible"
    else:
        try:
            chosen = await check_ocr_allowed(session)
        except OcrBlocked as error:
            blocked = error.code
    cached = 0
    if chosen and pages and version.file_sha256 and not blocked:
        cached = len(await cached_pages(session, version.file_sha256, pages, chosen))
    month = this_month()
    reserved, used = await month_usage(session, month)
    workspace = await current_workspace(session)
    low = list(
        await session.scalars(
            select(Page.page_number)
            .where(Page.version_id == version.id, Page.ocr_result == OcrResult.LOW.value)
            .order_by(Page.page_number)
        )
    )
    result = Estimate(
        pages=len(pages),
        cached=cached,
        provider=chosen.provider if chosen else None,
        model=chosen.model if chosen else None,
        month=month,
        month_cap=workspace.ocr_pages_per_month,
        month_reserved=reserved,
        month_used=used,
        blocked=blocked,
        low_confidence_pages=low,
    )
    if not result.blocked and result.to_bill > result.month_left:
        result.blocked = "ocr_allowance_exceeded"
    return result


async def _paused_job(session: AsyncSession, version_id: uuid.UUID) -> DocumentVersion:
    version = await session.scalar(select(DocumentVersion).where(DocumentVersion.id == version_id))
    job = await session.scalar(select(IngestionJob).where(IngestionJob.version_id == version_id))
    if (
        version is None
        or job is None
        or version.state != VersionState.AWAITING_OCR.value
        or job.state != JobState.PAUSED.value
    ):
        raise OcrBlocked("not_waiting_for_ocr")
    return version


async def approve(session: AsyncSession, version_id: uuid.UUID, expected: int) -> Estimate:
    """Reserve the pages and queue the job. `expected` is the number of pages to bill that the
    admin was shown. The caller adds its audit entry and commits."""
    version = await _paused_job(session, version_id)
    found = await estimate(session, version)
    if found.blocked:
        raise OcrBlocked(found.blocked)
    if found.to_bill != expected:
        raise OcrBlocked("estimate_changed")
    count, month = found.to_bill, found.month
    await session.commit()
    if count:
        await _ensure_usage_row(session, month)
        cap = (await current_workspace(session)).ocr_pages_per_month
        # One statement checks and reserves, so approvals at the same moment cannot both fit.
        reserved = await session.execute(
            update(OcrUsage)
            .where(
                OcrUsage.month == month,
                OcrUsage.pages_reserved + OcrUsage.pages_used + count <= cap,
            )
            .values(pages_reserved=OcrUsage.pages_reserved + count)
            .execution_options(synchronize_session=False)
        )
        if reserved.rowcount != 1:
            await session.rollback()
            raise OcrBlocked("ocr_allowance_exceeded")
    await _queue(session, version_id, count, month if count else None)
    return found


async def decline(session: AsyncSession, version_id: uuid.UUID) -> int:
    """Publish without the waiting pages; they stay without passages. Returns how many. The
    caller adds its audit entry and commits."""
    await _paused_job(session, version_id)
    declined = await session.execute(
        update(Page)
        .where(Page.version_id == version_id, *waiting())
        .values(ocr_result=OcrResult.DECLINED.value)
        .execution_options(synchronize_session=False)
    )
    await _queue(session, version_id, 0, None)
    return declined.rowcount


async def _queue(
    session: AsyncSession, version_id: uuid.UUID, reserved: int, month: date | None
) -> None:
    queued = await session.execute(
        update(IngestionJob)
        .where(IngestionJob.version_id == version_id, IngestionJob.state == JobState.PAUSED.value)
        .values(
            state=JobState.QUEUED.value,
            error_code=None,
            ocr_approved_at=datetime.now(UTC),
            ocr_month=month,
            ocr_pages_reserved=reserved,
            attempts_at_approval=IngestionJob.attempts,
        )
        .execution_options(synchronize_session=False)
    )
    if queued.rowcount != 1:
        await session.rollback()
        raise OcrBlocked("not_waiting_for_ocr")
    await session.execute(
        update(DocumentVersion)
        .where(DocumentVersion.id == version_id)
        .values(error_code=None)
        .execution_options(synchronize_session=False)
    )


async def _ensure_usage_row(session: AsyncSession, month: date) -> None:
    """In its own transaction: of two first approvals in a month, one adds the row."""
    if await session.scalar(select(OcrUsage.id).where(OcrUsage.month == month)) is None:
        session.add(OcrUsage(month=month, pages_reserved=0, pages_used=0))
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
    else:
        await session.commit()


async def use_page(session: AsyncSession, month: date | None) -> None:
    """One reserved page becomes a used one. Inside the page's own save."""
    await session.execute(
        update(OcrUsage)
        .where(OcrUsage.month == month, OcrUsage.pages_reserved >= 1)
        .values(
            pages_reserved=OcrUsage.pages_reserved - 1,
            pages_used=OcrUsage.pages_used + 1,
        )
        .execution_options(synchronize_session=False)
    )


async def release(session: AsyncSession, job_id: uuid.UUID) -> None:
    """Return a job's unused pages to the month. Inside an open transaction that holds the job
    row: within `fenced`, or on a job that is not running."""
    row = (
        await session.execute(
            select(IngestionJob.ocr_pages_reserved, IngestionJob.ocr_month).where(
                IngestionJob.id == job_id
            )
        )
    ).first()
    if row is None or not row.ocr_pages_reserved or row.ocr_month is None:
        return
    count = row.ocr_pages_reserved
    await session.execute(
        update(OcrUsage)
        .where(OcrUsage.month == row.ocr_month)
        .values(
            pages_reserved=case(
                (OcrUsage.pages_reserved >= count, OcrUsage.pages_reserved - count), else_=0
            )
        )
        .execution_options(synchronize_session=False)
    )
    await session.execute(
        update(IngestionJob)
        .where(IngestionJob.id == job_id)
        .values(ocr_pages_reserved=0)
        .execution_options(synchronize_session=False)
    )
