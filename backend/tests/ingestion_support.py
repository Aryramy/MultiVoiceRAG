"""Shared set-up for worker and vector tests: a workspace with a stored file and a waiting job."""

import hashlib
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select, update

from app.adapters.files import FileStore, storage_key
from app.core.crypto import SecretBox
from app.core.secrets_context import provider_key_context
from app.db.models import (
    Document,
    DocumentVersion,
    IngestionJob,
    OcrSettings,
    ProviderKey,
    Workspace,
)
from app.db.session import Database, Scope

FAKE_KEY = "fake-key-for-ocr-tests-0000"
VISION_MODEL = "gpt-4.1-x"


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
                file_sha256=hashlib.sha256(content).hexdigest(),
            )
        )
        await session.flush()
        session.add(IngestionJob(version_id=version_id))
        await session.commit()
    return document_id, version_id


async def ocr_ready(
    database: Database,
    box: SecretBox,
    workspace_id: uuid.UUID,
    provider: str = "openai",
    model: str = VISION_MODEL,
    paid_tier_confirmed: bool = False,
) -> None:
    """A saved key whose model reads images, chosen for OCR. Like the admin screens would."""
    async with database.session(Scope(workspace_id)) as session:
        key_id = uuid.uuid4()
        session.add(
            ProviderKey(
                id=key_id,
                provider=provider,
                secret=box.encrypt(FAKE_KEY, provider_key_context(workspace_id, key_id)),
                key_version=box.version,
                hint="",
                models=[{"id": model, "capabilities": ["llm", "vision"]}],
                voices=[],
            )
        )
        session.add(
            OcrSettings(provider=provider, model=model, paid_tier_confirmed=paid_tier_confirmed)
        )
        await session.commit()


async def change_workspace(database: Database, workspace_id: uuid.UUID, **values) -> None:
    """As the operator would."""
    async with database.session(Scope(workspace_id, operator=True)) as session:
        await session.execute(
            update(Workspace)
            .where(Workspace.id == workspace_id)
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        await session.commit()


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
