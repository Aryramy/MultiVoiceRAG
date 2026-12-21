"""OCR from estimate to searchable page: approval, the allowance, the cache, the provider gate
and resuming. Simulated OCR, so no provider is called. Runs on both databases."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.adapters.ocr import PROMPT_VERSION
from app.db.models import (
    Chunk,
    Document,
    IngestionJob,
    OcrCache,
    OcrResult,
    OcrUsage,
    Page,
    ProviderKey,
)
from app.db.session import Scope
from app.ingestion import ocr_plan, sandbox
from app.ingestion.deletion import request_document_deletion
from app.providers import ProviderError
from tests import samples
from tests.ingestion_support import (
    change_workspace,
    job_and_version,
    new_workspace,
    ocr_ready,
    queue_file,
)
from tests.test_worker import ENGLISH_PAGE, run_all, search, stored

TEXT_PAGE = ENGLISH_PAGE[:120]


@pytest.fixture
def ocr(ingestion):
    """The simulated reader the worker uses."""
    return ingestion.worker.ocr.ocr


async def scanned(ingestion, workspace_id, pages=3, seed=0, document_id=None, content=None):
    """A PDF whose first page has text and the rest are scans, read until it waits for OCR.
    Each new PDF gets its own internal ID, so pass `content` to store the same file again."""
    content = content or samples.scan_pdf(pages, {1: TEXT_PAGE}, seed=seed)
    document_id, version_id = await queue_file(
        ingestion.database, ingestion.files, workspace_id, content, "pdf", document_id=document_id
    )
    await run_all(ingestion, workspace_id)
    job, version = await job_and_version(ingestion.database, workspace_id, version_id)
    assert (job.state, version.state) == ("paused", "awaiting_ocr")
    return document_id, version_id


async def estimate(ingestion, workspace_id, version_id) -> ocr_plan.Estimate:
    async with ingestion.database.session(Scope(workspace_id)) as session:
        _, version = await job_and_version(ingestion.database, workspace_id, version_id)
        return await ocr_plan.estimate(session, version)


async def approve(ingestion, workspace_id, version_id, expected) -> None:
    async with ingestion.database.session(Scope(workspace_id)) as session:
        await ocr_plan.approve(session, version_id, expected)
        await session.commit()


async def usage(ingestion, workspace_id) -> tuple[int, int]:
    async with ingestion.database.session(Scope(workspace_id)) as session:
        return await ocr_plan.month_usage(session, ocr_plan.this_month())


async def cache_rows(ingestion, workspace_id) -> list[OcrCache]:
    async with ingestion.database.session(Scope(workspace_id)) as session:
        return list(await session.scalars(select(OcrCache).order_by(OcrCache.page_number)))


# The whole way


async def test_approved_ocr_reads_only_the_waiting_pages(ingestion, ocr, monkeypatch):
    workspace_id = await new_workspace(ingestion.database)
    await ocr_ready(ingestion.database, ingestion.box, workspace_id)
    document_id, version_id = await scanned(ingestion, workspace_id)

    found = await estimate(ingestion, workspace_id, version_id)
    assert (found.pages, found.cached, found.to_bill, found.blocked) == (2, 0, 2, None)
    assert (found.provider, found.month_cap, found.month_left) == ("openai", 2000, 2000)

    ran = []
    real = sandbox.run

    async def watched(arguments, seconds, memory_mb):
        ran.append(arguments[1])
        return await real(arguments, seconds, memory_mb)

    monkeypatch.setattr(sandbox, "run", watched)
    await approve(ingestion, workspace_id, version_id, 2)
    assert await usage(ingestion, workspace_id) == (2, 0)
    await run_all(ingestion, workspace_id)

    # Only the two scans were drawn; the file was not read for text again.
    assert ran == ["app.ingestion.render_page", "app.ingestion.render_page"]
    assert ocr.calls == [2, 3]
    job, version = await job_and_version(ingestion.database, workspace_id, version_id)
    assert (job.state, job.error_code, job.ocr_pages_reserved) == ("done", None, 0)
    assert (version.state, version.language) == ("searchable", "mixed")
    pages, chunks, points = await stored(ingestion, workspace_id, version_id)
    assert [(p.source, p.ocr_result) for p in pages] == [
        ("text", None),
        ("ocr", "high"),
        ("ocr", "high"),
    ]
    assert pages[1].quality == "low_text" and "scanned page 2" in pages[1].text
    assert sorted(points) == sorted(c.vector_id for c in chunks)
    assert {c.page_start for c in chunks} == {1, 2, 3}
    assert await usage(ingestion, workspace_id) == (0, 2)
    cached = await cache_rows(ingestion, workspace_id)
    assert [(c.page_number, c.prompt_version) for c in cached] == [
        (2, PROMPT_VERSION),
        (3, PROMPT_VERSION),
    ]
    hits = await search(ingestion, workspace_id, "Simulated text of scanned page 3")
    assert hits and hits[0].document_id == document_id


async def test_cached_pages_cost_nothing_and_stay_in_their_workspace(ingestion, ocr):
    workspace_id = await new_workspace(ingestion.database)
    other = await new_workspace(ingestion.database)
    for each in (workspace_id, other):
        await ocr_ready(ingestion.database, ingestion.box, each)
    content = samples.scan_pdf(3, {1: TEXT_PAGE})
    _, first = await scanned(ingestion, workspace_id, content=content)
    await approve(ingestion, workspace_id, first, 2)
    await run_all(ingestion, workspace_id)

    # The same file again, as another document of the same workspace.
    _, again = await scanned(ingestion, workspace_id, content=content)
    found = await estimate(ingestion, workspace_id, again)
    assert (found.pages, found.cached, found.to_bill) == (2, 2, 0)
    await approve(ingestion, workspace_id, again, 0)
    await run_all(ingestion, workspace_id)
    _, version = await job_and_version(ingestion.database, workspace_id, again)
    assert version.state == "searchable"
    assert ocr.calls == [2, 3]
    assert await usage(ingestion, workspace_id) == (0, 2)

    # Another workspace never sees that cache: it would reveal the file is held elsewhere.
    _, theirs = await scanned(ingestion, other, content=content)
    assert (await estimate(ingestion, other, theirs)).cached == 0


# Approval and the allowance


async def test_approval_needs_the_count_shown_and_room_this_month(ingestion):
    workspace_id = await new_workspace(ingestion.database)
    await ocr_ready(ingestion.database, ingestion.box, workspace_id)
    _, version_id = await scanned(ingestion, workspace_id)

    with pytest.raises(ocr_plan.OcrBlocked, match="estimate_changed"):
        await approve(ingestion, workspace_id, version_id, 1)
    await change_workspace(ingestion.database, workspace_id, ocr_pages_per_month=1)
    found = await estimate(ingestion, workspace_id, version_id)
    assert (found.blocked, found.month_left) == ("ocr_allowance_exceeded", 1)
    with pytest.raises(ocr_plan.OcrBlocked, match="ocr_allowance_exceeded"):
        await approve(ingestion, workspace_id, version_id, 2)
    assert await usage(ingestion, workspace_id) == (0, 0)

    await change_workspace(ingestion.database, workspace_id, ocr_pages_per_month=2)
    await approve(ingestion, workspace_id, version_id, 2)
    with pytest.raises(ocr_plan.OcrBlocked, match="not_waiting_for_ocr"):
        await approve(ingestion, workspace_id, version_id, 2)
    assert await usage(ingestion, workspace_id) == (2, 0)


async def test_approvals_at_the_same_moment_cannot_both_fit(ingestion):
    workspace_id = await new_workspace(ingestion.database)
    await ocr_ready(ingestion.database, ingestion.box, workspace_id)
    _, first = await scanned(ingestion, workspace_id)
    _, second = await scanned(ingestion, workspace_id, seed=3)
    await change_workspace(ingestion.database, workspace_id, ocr_pages_per_month=3)

    results = await asyncio.gather(
        approve(ingestion, workspace_id, first, 2),
        approve(ingestion, workspace_id, second, 2),
        return_exceptions=True,
    )
    refused = [r for r in results if isinstance(r, ocr_plan.OcrBlocked)]
    assert len(refused) == 1 and refused[0].code == "ocr_allowance_exceeded"
    assert await usage(ingestion, workspace_id) == (2, 0)


@pytest.mark.parametrize(
    ("setup", "blocked"),
    [
        ({"choose": False}, "ocr_not_set_up"),
        ({"strict_local_only": True}, "strict_local_only"),
        ({"allowed_providers": ["gemini"]}, "provider_not_allowed"),
        ({"provider": "gemini", "model": "gemini-x"}, "gemini_paid_tier_required"),
        ({"capabilities": ["llm"]}, "model_cannot_read_images"),
    ],
)
async def test_ocr_is_blocked_until_the_workspace_may_use_its_model(ingestion, setup, blocked):
    workspace_id = await new_workspace(ingestion.database)
    if setup.get("choose", True):
        await ocr_ready(
            ingestion.database,
            ingestion.box,
            workspace_id,
            provider=setup.get("provider", "openai"),
            model=setup.get("model", "gpt-4.1-x"),
        )
    if "capabilities" in setup:
        async with ingestion.database.session(Scope(workspace_id)) as session:
            await session.execute(
                update(ProviderKey).values(models=[{"id": "gpt-4.1-x", "capabilities": ["llm"]}])
            )
            await session.commit()
    changes = {k: v for k, v in setup.items() if k in ("strict_local_only", "allowed_providers")}
    if changes:
        await change_workspace(ingestion.database, workspace_id, **changes)
    _, version_id = await scanned(ingestion, workspace_id)
    assert (await estimate(ingestion, workspace_id, version_id)).blocked == blocked
    with pytest.raises(ocr_plan.OcrBlocked, match=blocked):
        await approve(ingestion, workspace_id, version_id, 2)


async def test_gemini_needs_the_paid_tier_confirmed(ingestion, ocr):
    workspace_id = await new_workspace(ingestion.database)
    await ocr_ready(
        ingestion.database,
        ingestion.box,
        workspace_id,
        provider="gemini",
        model="gemini-x",
        paid_tier_confirmed=True,
    )
    _, version_id = await scanned(ingestion, workspace_id)
    await approve(ingestion, workspace_id, version_id, 2)
    await run_all(ingestion, workspace_id)
    _, version = await job_and_version(ingestion.database, workspace_id, version_id)
    assert version.state == "searchable"


# When OCR has to stop


async def test_strict_mode_turned_on_mid_job_pauses_and_returns_the_rest(ingestion, ocr):
    workspace_id = await new_workspace(ingestion.database)
    await ocr_ready(ingestion.database, ingestion.box, workspace_id)
    _, version_id = await scanned(ingestion, workspace_id, pages=4)
    await approve(ingestion, workspace_id, version_id, 3)
    real = ocr.read_page

    async def then_strict(png, number):
        await change_workspace(ingestion.database, workspace_id, strict_local_only=True)
        return await real(png, number)

    ocr.read_page = then_strict
    await run_all(ingestion, workspace_id)

    # Page 2 was read before the change; nothing went out after it.
    assert ocr.calls == [2]
    job, version = await job_and_version(ingestion.database, workspace_id, version_id)
    assert (job.state, job.error_code, job.ocr_approved_at) == ("paused", "strict_local_only", None)
    assert job.ocr_pages_reserved == 0
    assert (version.state, version.error_code) == ("awaiting_ocr", "strict_local_only")
    assert await usage(ingestion, workspace_id) == (0, 1)
    assert (await estimate(ingestion, workspace_id, version_id)).pages == 2


@pytest.mark.parametrize("code", ["key_rejected", "model_cannot_read_images", "no_key"])
async def test_a_provider_refusal_pauses_and_returns_the_allowance(ingestion, ocr, code):
    workspace_id = await new_workspace(ingestion.database)
    await ocr_ready(ingestion.database, ingestion.box, workspace_id)
    _, version_id = await scanned(ingestion, workspace_id)
    await approve(ingestion, workspace_id, version_id, 2)

    async def refuse(png, number):
        raise ProviderError(code)

    ocr.read_page = refuse
    await run_all(ingestion, workspace_id)
    job, version = await job_and_version(ingestion.database, workspace_id, version_id)
    assert (job.state, job.error_code, version.error_code) == ("paused", code, code)
    assert await usage(ingestion, workspace_id) == (0, 0)

    # Approved again once fixed, it carries on.
    del ocr.read_page
    await approve(ingestion, workspace_id, version_id, 2)
    await run_all(ingestion, workspace_id)
    _, version = await job_and_version(ingestion.database, workspace_id, version_id)
    assert version.state == "searchable"
    assert await usage(ingestion, workspace_id) == (0, 2)


async def test_a_busy_provider_is_tried_again(ingestion, ocr):
    ingestion.settings.ocr_retry_seconds = 0
    workspace_id = await new_workspace(ingestion.database)
    await ocr_ready(ingestion.database, ingestion.box, workspace_id)
    _, version_id = await scanned(ingestion, workspace_id)
    await approve(ingestion, workspace_id, version_id, 2)
    real, failures = ocr.read_page, ["provider_rate_limited", "provider_unreachable"]

    async def busy(png, number):
        if failures:
            raise ProviderError(failures.pop(0))
        return await real(png, number)

    ocr.read_page = busy
    await run_all(ingestion, workspace_id)
    _, version = await job_and_version(ingestion.database, workspace_id, version_id)
    assert version.state == "searchable"
    assert await usage(ingestion, workspace_id) == (0, 2)


async def test_a_page_that_keeps_failing_the_schema_is_kept_unreadable(ingestion, ocr):
    ingestion.settings.ocr_retry_seconds = 0
    workspace_id = await new_workspace(ingestion.database)
    await ocr_ready(ingestion.database, ingestion.box, workspace_id)
    _, version_id = await scanned(ingestion, workspace_id, pages=2)
    await approve(ingestion, workspace_id, version_id, 1)

    async def garbled(png, number):
        raise ProviderError("ocr_bad_output")

    ocr.read_page = garbled
    await run_all(ingestion, workspace_id)
    _, version = await job_and_version(ingestion.database, workspace_id, version_id)
    pages, chunks, _ = await stored(ingestion, workspace_id, version_id)
    assert version.state == "searchable"
    assert (pages[1].source, pages[1].ocr_result) == ("skipped", "unreadable")
    assert {c.page_start for c in chunks} == {1}
    # The provider answered, so the page counts.
    assert await usage(ingestion, workspace_id) == (0, 1)


@pytest.mark.parametrize(
    ("confidence", "source", "indexed"),
    [(OcrResult.LOW, "ocr", True), (OcrResult.UNREADABLE, "skipped", False)],
)
async def test_doubtful_pages_are_marked_for_the_admin(ingestion, ocr, confidence, source, indexed):
    workspace_id = await new_workspace(ingestion.database)
    await ocr_ready(ingestion.database, ingestion.box, workspace_id)
    _, version_id = await scanned(ingestion, workspace_id, pages=2)
    ocr.confidence = confidence
    await approve(ingestion, workspace_id, version_id, 1)
    await run_all(ingestion, workspace_id)

    _, version = await job_and_version(ingestion.database, workspace_id, version_id)
    pages, chunks, _ = await stored(ingestion, workspace_id, version_id)
    assert version.state == "searchable"
    assert (pages[1].source, pages[1].ocr_result) == (source, confidence.value)
    assert (2 in {c.page_start for c in chunks}) is indexed
    low = (await estimate(ingestion, workspace_id, version_id)).low_confidence_pages
    assert low == ([2] if confidence is OcrResult.LOW else [])


async def test_text_that_ocr_returns_unusable_is_not_indexed(ingestion, ocr):
    workspace_id = await new_workspace(ingestion.database)
    await ocr_ready(ingestion.database, ingestion.box, workspace_id)
    _, version_id = await scanned(ingestion, workspace_id, pages=2)
    # Presentation forms: the same check as for extracted text.
    ocr.texts[2] = "ﻣﺮﺣﺒﺎ ﺑﺎﻟﻌﺎﻟﻢ ﻭﺍﻫﻼ ﺑﻜﻢ ﻓﻲ ﺍﻟﻌﻴﺎﺩﺓ"
    await approve(ingestion, workspace_id, version_id, 1)
    await run_all(ingestion, workspace_id)
    pages, _, _ = await stored(ingestion, workspace_id, version_id)
    assert (pages[1].source, pages[1].ocr_result) == ("skipped", "unreadable")


# Resuming and stopping


async def test_a_worker_that_dies_mid_ocr_loses_and_doubles_nothing(ingestion, ocr):
    workspace_id = await new_workspace(ingestion.database)
    await ocr_ready(ingestion.database, ingestion.box, workspace_id)
    _, version_id = await scanned(ingestion, workspace_id, pages=4)
    await approve(ingestion, workspace_id, version_id, 3)
    real, crashed = ocr.read_page, []

    async def dies_once(png, number):
        if number == 3 and not crashed:
            crashed.append(number)
            raise RuntimeError("worker killed")
        return await real(png, number)

    ocr.read_page = dies_once
    with pytest.raises(RuntimeError):
        await ingestion.worker.run_workspace(workspace_id)
    # The dead worker's lease runs out.
    async with ingestion.database.session(Scope(workspace_id)) as session:
        await session.execute(
            update(IngestionJob)
            .where(IngestionJob.version_id == version_id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()
    await run_all(ingestion, workspace_id)

    # Page 2 was saved before the crash, so only page 3 was read again (the crash came first).
    assert ocr.calls == [2, 3, 4] and crashed == [3]
    job, version = await job_and_version(ingestion.database, workspace_id, version_id)
    assert (job.state, version.state, job.attempts - job.attempts_at_approval) == (
        "done",
        "searchable",
        2,
    )
    pages, chunks, points = await stored(ingestion, workspace_id, version_id)
    assert [p.source for p in pages] == ["text", "ocr", "ocr", "ocr"]
    assert sorted(points) == sorted(c.vector_id for c in chunks)
    assert len(await cache_rows(ingestion, workspace_id)) == 3
    assert await usage(ingestion, workspace_id) == (0, 3)


async def test_files_that_cannot_be_drawn_can_be_published_without_ocr(ingestion):
    workspace_id = await new_workspace(ingestion.database)
    await ocr_ready(ingestion.database, ingestion.box, workspace_id)
    text = f"{ENGLISH_PAGE}\n" + "ﻣﺮﺣﺒﺎ ﺑﺎﻟﻌﺎﻟﻢ ﻭﺍﻫﻼ ﺑﻜﻢ ﻓﻲ ﺍﻟﻌﻴﺎﺩﺓ " * 200
    _, version_id = await queue_file(
        ingestion.database, ingestion.files, workspace_id, text.encode(), "txt"
    )
    await run_all(ingestion, workspace_id)
    found = await estimate(ingestion, workspace_id, version_id)
    assert found.blocked == "ocr_not_possible" and found.pages >= 1
    with pytest.raises(ocr_plan.OcrBlocked, match="ocr_not_possible"):
        await approve(ingestion, workspace_id, version_id, found.to_bill)

    async with ingestion.database.session(Scope(workspace_id)) as session:
        assert await ocr_plan.decline(session, version_id) == found.pages
        await session.commit()
    await run_all(ingestion, workspace_id)
    _, version = await job_and_version(ingestion.database, workspace_id, version_id)
    pages, _, _ = await stored(ingestion, workspace_id, version_id)
    assert version.state == "searchable"
    assert "declined" in {p.ocr_result for p in pages}


async def test_deleting_a_document_stops_its_ocr_and_returns_the_allowance(ingestion, ocr):
    workspace_id = await new_workspace(ingestion.database)
    await ocr_ready(ingestion.database, ingestion.box, workspace_id)
    document_id, version_id = await scanned(ingestion, workspace_id, pages=4)
    await approve(ingestion, workspace_id, version_id, 3)
    real = ocr.read_page

    async def then_deleted(png, number):
        async with ingestion.database.session(Scope(workspace_id)) as session:
            document = await session.scalar(select(Document).where(Document.id == document_id))
            await request_document_deletion(session, document, None)
            await session.commit()
        return await real(png, number)

    ocr.read_page = then_deleted
    await run_all(ingestion, workspace_id)
    assert ocr.calls == [2]
    job, version = await job_and_version(ingestion.database, workspace_id, version_id)
    assert (job.state, job.error_code, version.state) == ("failed", "deleted", "failed")
    assert await usage(ingestion, workspace_id) == (0, 1)


async def test_a_waiting_job_that_is_deleted_returns_its_allowance_at_once(ingestion):
    workspace_id = await new_workspace(ingestion.database)
    await ocr_ready(ingestion.database, ingestion.box, workspace_id)
    document_id, version_id = await scanned(ingestion, workspace_id)
    await approve(ingestion, workspace_id, version_id, 2)
    async with ingestion.database.session(Scope(workspace_id)) as session:
        document = await session.scalar(select(Document).where(Document.id == document_id))
        await request_document_deletion(session, document, None)
        await session.commit()
    job, _ = await job_and_version(ingestion.database, workspace_id, version_id)
    assert (job.state, job.error_code, job.ocr_pages_reserved) == ("failed", "deleted", 0)
    assert await usage(ingestion, workspace_id) == (0, 0)


async def test_usage_rows_belong_to_one_workspace(ingestion):
    workspace_id = await new_workspace(ingestion.database)
    other = await new_workspace(ingestion.database)
    await ocr_ready(ingestion.database, ingestion.box, workspace_id)
    _, version_id = await scanned(ingestion, workspace_id)
    await approve(ingestion, workspace_id, version_id, 2)
    assert await usage(ingestion, other) == (0, 0)
    async with ingestion.database.session(Scope(other)) as session:
        assert (await session.scalars(select(OcrUsage))).all() == []
        assert (await session.scalars(select(Page))).all() == []
        assert (await session.scalars(select(Chunk))).all() == []
