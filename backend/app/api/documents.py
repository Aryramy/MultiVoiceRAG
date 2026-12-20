"""Document uploads. Admins only.

Two steps. The first records the name, who may see the file and the patient-data confirmation,
and returns a reservation. The second streams the file into it, once, by the same admin.
"""

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import BaseModel, StringConstraints
from sqlalchemy import select, update
from starlette.requests import ClientDisconnect

from app.adapters.files import storage_key
from app.api.deps import Access, AdminDep, ServicesDep
from app.core.errors import fail
from app.db.models import (
    Document,
    DocumentVersion,
    FileKind,
    IngestionJob,
    Membership,
    Role,
    VersionState,
    Visibility,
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


class UploadIn(BaseModel):
    file_name: Annotated[str, StringConstraints(min_length=1, max_length=1000)]
    visibility: Visibility
    no_patient_data: bool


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
    error: str | None
    created_at: datetime


def _out(document: Document, version: DocumentVersion) -> DocumentOut:
    return DocumentOut(
        id=document.id,
        version_id=version.id,
        title=document.title,
        visibility=document.visibility,
        kind=version.kind,
        state=version.state,
        size_bytes=version.size_bytes,
        page_count=version.page_count,
        error=version.error_code,
        created_at=version.created_at,
    )


def _documents():
    return (
        select(Document, DocumentVersion)
        .join(DocumentVersion, DocumentVersion.document_id == Document.id)
        .where(Document.deleted_at.is_(None))
        .order_by(DocumentVersion.created_at.desc(), DocumentVersion.id)
    )


@router.get("")
async def list_documents(access: AdminDep) -> list[DocumentOut]:
    return [_out(*row) for row in await access.session.execute(_documents())]


@router.get("/{document_id}")
async def read_document(document_id: uuid.UUID, access: AdminDep) -> DocumentOut:
    row = (await access.session.execute(_documents().where(Document.id == document_id))).first()
    if row is None:
        raise fail(404, "not_found")
    return _out(*row)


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
