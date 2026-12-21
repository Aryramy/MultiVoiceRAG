"""Shared set-up for worker and vector tests: a workspace with a stored file and a waiting job."""

import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from app.adapters.files import FileStore, storage_key
from app.db.models import Document, DocumentVersion, IngestionJob, Workspace
from app.db.session import Database, Scope


async def new_workspace(database: Database) -> uuid.UUID:
    workspace_id = uuid.uuid4()
    async with database.session(Scope(workspace_id, operator=True)) as session:
        session.add(Workspace(id=workspace_id, name="Test"))
        await session.commit()
    return workspace_id


async def queue_file(
    database: Database,
    files: FileStore,
    workspace_id: uuid.UUID,
    content: bytes,
    kind: str,
    visibility: str = "internal",
    document_id: uuid.UUID | None = None,
) -> tuple[uuid.UUID, uuid.UUID]:
    """Like a finished upload: the file stored and a job waiting. Returns document and version."""
    async with database.session(Scope(workspace_id)) as session:
        if document_id is None:
            document_id = uuid.uuid4()
            session.add(Document(id=document_id, title=f"sample.{kind}", visibility=visibility))
            await session.flush()
        version_id = uuid.uuid4()
        key = storage_key(workspace_id, version_id)
        path = files.local_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        session.add(
            DocumentVersion(
                id=version_id,
                document_id=document_id,
                kind=kind,
                state="queued",
                upload_expires_at=datetime.now(UTC),
                storage_key=key,
                size_bytes=len(content),
            )
        )
        await session.flush()
        session.add(IngestionJob(version_id=version_id))
        await session.commit()
    return document_id, version_id


async def job_and_version(database: Database, workspace_id: uuid.UUID, version_id: uuid.UUID):
    async with database.session(Scope(workspace_id)) as session:
        job = await session.scalar(
            select(IngestionJob).where(IngestionJob.version_id == version_id)
        )
        version = await session.scalar(
            select(DocumentVersion).where(DocumentVersion.id == version_id)
        )
        return job, version


def delete_and_confirm(*paths: Path) -> None:
    """The files of a finished test must be removable on Windows, where open files are locked."""
    for path in paths:
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
        assert not path.exists(), f"{path.name} could not be deleted"
