"""Documents. Admins upload, replace, delete and approve OCR; members download what they may see.

Uploads take two steps. The first records the name, who may see the file and the patient-data
confirmation, and returns a reservation. The second streams the file into it, once, by the
same admin. A replacement is a new version of an existing document, uploaded the same way; the
old version stays searchable until the new one is complete.

Deleting ends search access at once. The deletion ledger removes the rest.
"""

import asyncio
import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import func, select, update
from starlette.requests import ClientDisconnect

from app.adapters.files import storage_key
from app.adapters.vector_store import VISIBLE_TO
from app.api.deps import Access, AdminDep, MemberDep, ServicesDep
from app.core import limits
from app.core.errors import fail
from app.db.models import (
    DeletionLedger,
    Document,
    DocumentVersion,
    FileKind,
    IngestionJob,
    JobState,
    Membership,
    OcrResult,
    Page,
    Role,
    VersionState,
    Visibility,
)
from app.ingestion import ocr_plan
from app.ingestion.deletion import (
    MAX_ATTEMPTS,
    ledgered,
    request_document_deletion,
    request_version_deletion,
)
from app.ingestion.uploads import (
    UploadRejected,
    clean_name,
    expire_uploads,
    inspect,
    kind_of,
    receive,
)

router = APIRouter(prefix="/api/workspaces/{workspace_id}/documents", tags=["documents"])
log = logging.getLogger(__name__)

# A version in one of these is still on its way, so a second replacement must wait.
IN_PROGRESS = (
    VersionState.AWAITING_UPLOAD.value,
    VersionState.RECEIVING.value,
    VersionState.QUEUED.value,
    VersionState.PROCESSING.value,
    VersionState.AWAITING_OCR.value,
)
# Versions with a stored, checked file.
STORED = (
    VersionState.QUEUED.value,
    VersionState.PROCESSING.value,
    VersionState.AWAITING_OCR.value,
    VersionState.FAILED.value,
    VersionState.SEARCHABLE.value,
    VersionState.SUPERSEDED.value,
)
MEDIA_TYPES = {
    FileKind.PDF.value: "application/pdf",
    FileKind.DOCX.value: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    FileKind.TXT.value: "text/plain",
    FileKind.MD.value: "text/markdown",
    FileKind.XLSX.value: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    FileKind.CSV.value: "text/csv",
}
# The gate's refusals are about permission; the rest are about the document's state.
FORBIDDEN = {"strict_local_only", "provider_not_allowed"}


class UploadIn(BaseModel):
    file_name: Annotated[str, StringConstraints(min_length=1, max_length=1000)]
    visibility: Visibility
    no_patient_data: bool


class ReplacementIn(BaseModel):
    file_name: Annotated[str, StringConstraints(min_length=1, max_length=1000)]
    no_patient_data: bool


class ApproveIn(BaseModel):
    # The pages to bill that the admin was shown. Another number means the estimate changed.
    expected_pages: int = Field(ge=0, le=100_000)


class EstimateOut(BaseModel):
    pages: int
    cached: int
    to_bill: int
    provider: str | None
    model: str | None
    month: date
    month_cap: int
    month_left: int
    blocked: str | None
    low_confidence_pages: list[int]


class DeletionOut(BaseModel):
    target_type: str
    target_id: uuid.UUID
    requested_at: datetime
    attempts: int
    error: str | None
    stuck: bool


class UploadOut(BaseModel):
    document_id: uuid.UUID
    version_id: uuid.UUID
    expires_at: datetime
    max_bytes: int


class DocumentOut(BaseModel):
    id: uuid.UUID
    version_id: uuid.UUID
    title: str
    visibility: Visibility
    kind: FileKind
    state: VersionState
    size_bytes: int | None
    page_count: int | None
    # Pages the worker has read and saved so far, pages still waiting for OCR, and pages OCR read
    # with low confidence (the admin should check those).
    pages_read: int
    ocr_waiting: int
    ocr_low: int
    # The admin approved OCR and the worker has not finished reading the pages yet.
    ocr_approved: bool
    error: str | None
    created_at: datetime


def _out(
    document: Document,
    version: DocumentVersion,
    pages_read: int = 0,
    ocr_waiting: int = 0,
    ocr_low: int = 0,
    ocr_approved: int = 0,
) -> DocumentOut:
    return DocumentOut(
        id=document.id,
        version_id=version.id,
        title=document.title,
        visibility=document.visibility,
        kind=version.kind,
        state=version.state,
        size_bytes=version.size_bytes,
        page_count=version.page_count,
        pages_read=pages_read,
        ocr_waiting=ocr_waiting,
        ocr_low=ocr_low,
        ocr_approved=bool(ocr_approved),
        error=version.error_code,
        created_at=version.created_at,
    )


def _documents():
    pages_read = (
        select(func.count())
        .select_from(Page)
        .where(Page.version_id == DocumentVersion.id)
        .scalar_subquery()
    )
    # The same test the OCR estimate uses.
    ocr_waiting = (
        select(func.count())
        .select_from(Page)
        .where(Page.version_id == DocumentVersion.id, *ocr_plan.waiting())
        .scalar_subquery()
    )
    ocr_low = (
        select(func.count())
        .select_from(Page)
        .where(Page.version_id == DocumentVersion.id, Page.ocr_result == OcrResult.LOW.value)
        .scalar_subquery()
    )
    # Approved, and the worker has not finished the OCR pass: the version still says it is
    # waiting for OCR until the worker claims it, so the screen needs this to say "on its way".
    ocr_approved = (
        select(func.count())
        .select_from(IngestionJob)
        .where(
            IngestionJob.version_id == DocumentVersion.id,
            IngestionJob.ocr_approved_at.is_not(None),
            IngestionJob.state.in_((JobState.QUEUED.value, JobState.RUNNING.value)),
        )
        .scalar_subquery()
    )
    return (
        select(Document, DocumentVersion, pages_read, ocr_waiting, ocr_low, ocr_approved)
        .join(DocumentVersion, DocumentVersion.document_id == Document.id)
        .where(Document.deleted_at.is_(None), ~ledgered(DocumentVersion.id))
        .order_by(DocumentVersion.created_at.desc(), DocumentVersion.id)
    )


@router.get("")
async def list_documents(access: AdminDep) -> list[DocumentOut]:
    return [_out(*row) for row in await access.session.execute(_documents())]


@router.get("/deletions")
async def list_deletions(access: AdminDep) -> list[DeletionOut]:
    """Deletions not finished yet. `stuck` ones are retried no more by themselves."""
    rows = await access.session.scalars(
        select(DeletionLedger)
        .where(DeletionLedger.completed_at.is_(None))
        .order_by(DeletionLedger.requested_at, DeletionLedger.id)
    )
    return [
        DeletionOut(
            target_type=entry.target_type,
            target_id=entry.target_id,
            requested_at=entry.requested_at,
            attempts=entry.attempts,
            error=entry.last_error,
            stuck=entry.attempts >= MAX_ATTEMPTS,
        )
        for entry in rows
    ]


@router.get("/{document_id}")
async def read_document(document_id: uuid.UUID, access: AdminDep) -> DocumentOut:
    """The newest version, which may still be on its way."""
    row = (await access.session.execute(_documents().where(Document.id == document_id))).first()
    if row is None:
        raise fail(404, "not_found")
    return _out(*row)


async def _version_out(
    access: Access, document_id: uuid.UUID, version_id: uuid.UUID
) -> DocumentOut:
    row = (
        await access.session.execute(
            _documents().where(Document.id == document_id, DocumentVersion.id == version_id)
        )
    ).first()
    if row is None:
        raise fail(404, "not_found")
    return _out(*row)


async def _live_document(access: Access, document_id: uuid.UUID) -> Document:
    document = await access.session.scalar(
        select(Document).where(Document.id == document_id, Document.deleted_at.is_(None))
    )
    if document is None:
        raise fail(404, "not_found")
    return document


async def _live_version(
    access: Access, document_id: uuid.UUID, version_id: uuid.UUID
) -> DocumentVersion:
    version = await access.session.scalar(
        select(DocumentVersion)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(
            DocumentVersion.id == version_id,
            DocumentVersion.document_id == document_id,
            Document.deleted_at.is_(None),
            ~ledgered(DocumentVersion.id),
        )
    )
    if version is None:
        raise fail(404, "not_found")
    return version


# Download


@router.get("/{document_id}/file")
async def download(
    document_id: uuid.UUID,
    access: MemberDep,
    services: ServicesDep,
    version_id: uuid.UUID | None = None,
) -> FileResponse:
    """The searchable version's original file, for anyone whose role may see the document.
    Admins may also name another version. Anything else is "not found", so a document's
    existence is never revealed."""
    visible = [v.value for v in VISIBLE_TO[access.role]]
    query = (
        select(Document, DocumentVersion)
        .join(DocumentVersion, DocumentVersion.document_id == Document.id)
        .where(
            Document.id == document_id,
            Document.deleted_at.is_(None),
            Document.visibility.in_(visible),
            DocumentVersion.storage_key.is_not(None),
            ~ledgered(DocumentVersion.id),
        )
    )
    if version_id is None:
        query = query.where(DocumentVersion.state == VersionState.SEARCHABLE.value)
    elif access.role is Role.ADMIN:
        query = query.where(DocumentVersion.id == version_id, DocumentVersion.state.in_(STORED))
    else:
        raise fail(404, "not_found")
    row = (await access.session.execute(query)).first()
    await access.session.commit()
    if row is None:
        raise fail(404, "not_found")
    document, version = row
    path = services.files.local_path(version.storage_key)
    if not path.is_file():
        raise fail(404, "not_found")
    log.info("Download: %s by %s", version.id, access.user_id)
    return FileResponse(
        path,
        media_type=MEDIA_TYPES[version.kind],
        headers={
            "Content-Disposition": _attachment(document.title),
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


def _attachment(title: str) -> str:
    """Always a download, never shown in the page. The name is given twice: plain ASCII for
    old browsers and percent-encoded UTF-8 for the rest (RFC 6266)."""
    plain = "".join(
        c if c.isascii() and c.isprintable() and c not in '"\\;' else "_" for c in title
    )
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(title, safe='')}"


# Replacement and deletion


@router.post("/{document_id}/versions", status_code=201)
async def reserve_replacement(
    document_id: uuid.UUID, body: ReplacementIn, access: AdminDep, services: ServicesDep
) -> UploadOut:
    """A new version of the document. Its title and visibility stay as they are."""
    if not body.no_patient_data:
        raise fail(422, "patient_data_not_confirmed")
    name = clean_name(body.file_name)
    if not name or len(name) > 255:
        raise fail(422, "invalid_input")
    try:
        kind = kind_of(name)
    except UploadRejected as error:
        raise fail(error.status, error.code) from None
    await expire_uploads(access.session, services.files)
    document = await _live_document(access, document_id)
    busy = await access.session.scalar(
        select(DocumentVersion.id).where(
            DocumentVersion.document_id == document.id,
            DocumentVersion.state.in_(IN_PROGRESS),
            ~ledgered(DocumentVersion.id),
        )
    )
    if busy is not None:
        raise fail(409, "replacement_in_progress")
    if await limits.page_room(access.session, document.id) < 1:
        raise fail(409, "page_limit_reached")
    version = DocumentVersion(
        id=uuid.uuid4(),
        document_id=document.id,
        kind=kind.value,
        state=VersionState.AWAITING_UPLOAD.value,
        upload_expires_at=datetime.now(UTC)
        + timedelta(minutes=services.settings.upload_reservation_minutes),
        created_by=access.user_id,
    )
    access.session.add(version)
    access.audit("document.no_patient_data_confirmed", version.id)
    access.audit("document.replacement_reserved", version.id)
    await access.session.commit()
    return UploadOut(
        document_id=document.id,
        version_id=version.id,
        expires_at=version.upload_expires_at,
        max_bytes=services.settings.max_upload_bytes,
    )


@router.delete("/{document_id}", status_code=204)
async def delete_document(document_id: uuid.UUID, access: AdminDep) -> None:
    """Search access ends now. File, text, vectors and OCR cache follow from the ledger."""
    document = await _live_document(access, document_id)
    await request_document_deletion(access.session, document, access.user_id)
    access.audit("document.deleted", document.id)
    await access.session.commit()


@router.delete("/{document_id}/versions/{version_id}", status_code=204)
async def delete_version(document_id: uuid.UUID, version_id: uuid.UUID, access: AdminDep) -> None:
    """For a version that is not the searchable one: a replacement to cancel, a failed upload,
    or one waiting for OCR. The searchable version goes with its document."""
    version = await _live_version(access, document_id, version_id)
    if version.state == VersionState.SEARCHABLE.value:
        raise fail(409, "version_is_searchable")
    await request_version_deletion(access.session, version, access.user_id)
    access.audit("document.version_deleted", version.id)
    await access.session.commit()


# OCR


def _estimate_out(found: ocr_plan.Estimate) -> EstimateOut:
    return EstimateOut(
        pages=found.pages,
        cached=found.cached,
        to_bill=found.to_bill,
        provider=found.provider,
        model=found.model,
        month=found.month,
        month_cap=found.month_cap,
        month_left=found.month_left,
        blocked=found.blocked,
        low_confidence_pages=found.low_confidence_pages,
    )


def _blocked(error: ocr_plan.OcrBlocked) -> Exception:
    return fail(403 if error.code in FORBIDDEN else 409, error.code)


@router.get("/{document_id}/versions/{version_id}/ocr")
async def ocr_estimate(
    document_id: uuid.UUID, version_id: uuid.UUID, access: AdminDep
) -> EstimateOut:
    """Pages waiting for OCR, how many the cache already holds, what is left this month, and
    anything that stops OCR now."""
    version = await _live_version(access, document_id, version_id)
    return _estimate_out(await ocr_plan.estimate(access.session, version))


@router.post("/{document_id}/versions/{version_id}/ocr/approve")
async def approve_ocr(
    document_id: uuid.UUID, version_id: uuid.UUID, body: ApproveIn, access: AdminDep
) -> DocumentOut:
    await _live_version(access, document_id, version_id)
    try:
        await ocr_plan.approve(access.session, version_id, body.expected_pages)
    except ocr_plan.OcrBlocked as error:
        raise _blocked(error) from None
    access.audit("document.ocr_approved", version_id)
    await access.session.commit()
    log.info("OCR approved: %s, %d pages", version_id, body.expected_pages)
    return await _version_out(access, document_id, version_id)


@router.post("/{document_id}/versions/{version_id}/ocr/skip")
async def skip_ocr(document_id: uuid.UUID, version_id: uuid.UUID, access: AdminDep) -> DocumentOut:
    """Publish without the waiting pages. They stay in the file but out of search."""
    await _live_version(access, document_id, version_id)
    try:
        await ocr_plan.decline(access.session, version_id)
    except ocr_plan.OcrBlocked as error:
        raise _blocked(error) from None
    access.audit("document.ocr_declined", version_id)
    await access.session.commit()
    return await _version_out(access, document_id, version_id)


@router.post("", status_code=201)
async def reserve_upload(body: UploadIn, access: AdminDep, services: ServicesDep) -> UploadOut:
    if not body.no_patient_data:
        raise fail(422, "patient_data_not_confirmed")
    title = clean_name(body.file_name)
    if not title or len(title) > 255:
        raise fail(422, "invalid_input")
    try:
        kind = kind_of(title)
    except UploadRejected as error:
        raise fail(error.status, error.code) from None

    await expire_uploads(access.session, services.files)
    # The exact count comes with the file; this only saves a pointless upload.
    if await limits.page_room(access.session) < 1:
        raise fail(409, "page_limit_reached")
    document = Document(
        id=uuid.uuid4(),
        title=title,
        visibility=body.visibility.value,
        created_by=access.user_id,
    )
    access.session.add(document)
    await access.session.flush()
    version = DocumentVersion(
        id=uuid.uuid4(),
        document_id=document.id,
        kind=kind.value,
        state=VersionState.AWAITING_UPLOAD.value,
        upload_expires_at=datetime.now(UTC)
        + timedelta(minutes=services.settings.upload_reservation_minutes),
        created_by=access.user_id,
    )
    access.session.add(version)
    access.audit("document.no_patient_data_confirmed", version.id)
    access.audit("document.upload_reserved", version.id)
    await access.session.commit()
    return UploadOut(
        document_id=document.id,
        version_id=version.id,
        expires_at=version.upload_expires_at,
        max_bytes=services.settings.max_upload_bytes,
    )


@router.put("/{document_id}/versions/{version_id}/file")
async def upload_file(
    document_id: uuid.UUID,
    version_id: uuid.UUID,
    request: Request,
    access: AdminDep,
    services: ServicesDep,
) -> DocumentOut:
    """The body is the file itself, not a form, so nothing buffers it before our own checks."""
    settings, files = services.settings, services.files
    declared = request.headers.get("content-length", "")
    if declared.isdecimal() and int(declared) > settings.max_upload_bytes:
        # Nothing was sent yet, so the reservation stays usable for a smaller file.
        raise fail(413, "file_too_large")
    kind = await _use_reservation(access, document_id, version_id, settings.upload_max_minutes)

    # No database connection is held from here until the file is ready.
    path, key = files.quarantine_path(version_id), storage_key(access.workspace_id, version_id)
    try:
        async with asyncio.timeout(settings.upload_max_minutes * 60):
            received = await receive(
                request.stream(), path, settings.max_upload_bytes, settings.upload_idle_seconds
            )
        async with services.check_slot:
            pages = await inspect(
                path, kind, settings.file_check_seconds, settings.file_check_memory_mb
            )
        # An upload can take an hour; the role may have been taken away meanwhile.
        if not await _still_admin(access):
            raise UploadRejected("not_allowed", 403)
        await access.session.commit()
        await files.accept(version_id, key)
        stored = await _finish(
            access,
            version_id,
            state=VersionState.QUEUED.value,
            file_sha256=received.sha256,
            size_bytes=received.size,
            storage_key=key,
            page_count=pages,
        )
        if not stored:
            raise UploadRejected("upload_expired", 410)
    except Exception as error:
        await access.session.rollback()
        rejected = _as_rejection(error)
        code = rejected.code if rejected else "upload_failed"
        await files.discard(version_id)
        await files.delete(key)
        await _finish(access, version_id, state=VersionState.REJECTED.value, error_code=code)
        log.info("Upload rejected: %s %s", version_id, code)
        if rejected is None:
            raise
        raise fail(rejected.status, rejected.code) from None
    return await read_document(document_id, access)


def _as_rejection(error: Exception) -> UploadRejected | None:
    if isinstance(error, UploadRejected):
        return error
    if isinstance(error, ClientDisconnect | TimeoutError):
        return UploadRejected("upload_interrupted", 408)
    return None


async def _use_reservation(
    access: Access, document_id: uuid.UUID, version_id: uuid.UUID, minutes: int
) -> str:
    """Works once: of several requests at the same moment, one changes the row."""
    now = datetime.now(UTC)
    mine = (
        DocumentVersion.id == version_id,
        DocumentVersion.document_id == document_id,
        DocumentVersion.created_by == access.user_id,
    )
    await access.session.commit()
    used = await access.session.execute(
        update(DocumentVersion)
        .where(
            *mine,
            DocumentVersion.state == VersionState.AWAITING_UPLOAD.value,
            DocumentVersion.upload_expires_at > now,
        )
        # Leaves time for the check, so clean-up never removes a file still being handled.
        .values(
            state=VersionState.RECEIVING.value,
            upload_expires_at=now + timedelta(minutes=minutes * 2),
        )
        .execution_options(synchronize_session=False)
    )
    version = await access.session.scalar(select(DocumentVersion).where(*mine))
    await access.session.commit()
    if version is None:
        raise fail(404, "not_found")
    if used.rowcount != 1:
        waiting = version.state in (VersionState.AWAITING_UPLOAD.value, VersionState.EXPIRED.value)
        raise fail(410, "upload_expired") if waiting else fail(409, "upload_used")
    return version.kind


async def _still_admin(access: Access) -> bool:
    role = await access.session.scalar(
        select(Membership.role).where(Membership.user_id == access.user_id)
    )
    return role == Role.ADMIN.value


async def _finish(access: Access, version_id: uuid.UUID, **values: object) -> bool:
    """Close the reservation, unless clean-up already did."""
    if values["state"] == VersionState.QUEUED.value:
        await limits.take_turn(access.session)
    done = await access.session.execute(
        update(DocumentVersion)
        .where(
            DocumentVersion.id == version_id,
            DocumentVersion.state == VersionState.RECEIVING.value,
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if done.rowcount != 1:
        await access.session.rollback()
        return False
    if values["state"] == VersionState.QUEUED.value:
        document_id = await access.session.scalar(
            select(DocumentVersion.document_id).where(DocumentVersion.id == version_id)
        )
        # Only PDF pages are known now. The worker checks the others when it has cut them.
        if (values["page_count"] or 1) > await limits.page_room(access.session, document_id):
            raise UploadRejected("page_limit_reached", 409)
        access.session.add(
            IngestionJob(
                workspace_id=access.workspace_id,
                version_id=version_id,
                total_pages=values["page_count"],
            )
        )
        access.audit("document.uploaded", version_id)
    else:
        access.audit("document.rejected", version_id)
    await access.session.commit()
    return True
