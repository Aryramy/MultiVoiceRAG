"""Receiving and checking one uploaded file."""

import asyncio
import hashlib
import json
import logging
import unicodedata
from collections.abc import AsyncIterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.files import FileStore, storage_key
from app.db.models import DocumentVersion, FileKind, VersionState, Workspace
from app.db.session import Database, Scope
from app.ingestion import sandbox

log = logging.getLogger(__name__)

WRITE_SIZE = 1024 * 1024
KINDS = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".txt": "txt",
    ".md": "md",
    ".markdown": "md",
    ".xlsx": "xlsx",
    ".csv": "csv",
}
OPEN_STATES = (VersionState.AWAITING_UPLOAD.value, VersionState.RECEIVING.value)


class UploadRejected(Exception):
    """`code` is one of ours, safe to show and to store."""

    def __init__(self, code: str, status: int = 422) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class Received:
    size: int
    sha256: str


def clean_name(name: str) -> str:
    """For display only; never part of a path. Drops folders and invisible characters.

    Direction overrides go too: they can make "fdp.exe" look like "exe.pdf".
    """
    last = name.replace("\\", "/").rsplit("/", 1)[-1]
    visible = "".join(c for c in last if unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co"))
    return visible.strip()


def kind_of(name: str) -> FileKind:
    kind = KINDS.get(Path(name).suffix.lower())
    if kind is None:
        raise UploadRejected("file_type_not_supported")
    return FileKind(kind)


async def receive(
    chunks: AsyncIterable[bytes], target: Path, max_bytes: int, idle_seconds: float
) -> Received:
    """Write to disk as data arrives, holding about 1 MB. Stops at the first byte too many."""
    digest, size, waiting = hashlib.sha256(), 0, bytearray()
    source = aiter(chunks)
    # "x" refuses to reuse a file, so two uploads can never write into the same one.
    file = await asyncio.to_thread(target.open, "xb")
    try:
        while True:
            try:
                async with asyncio.timeout(idle_seconds):
                    chunk = await anext(source, None)
            except TimeoutError:
                raise UploadRejected("upload_interrupted", 408) from None
            if chunk is None:
                break
            size += len(chunk)
            if size > max_bytes:
                raise UploadRejected("file_too_large", 413)
            digest.update(chunk)
            waiting += chunk
            if len(waiting) >= WRITE_SIZE:
                await asyncio.to_thread(file.write, waiting)
                waiting = bytearray()
        await asyncio.to_thread(file.write, waiting)
    finally:
        await asyncio.to_thread(file.close)
    if size == 0:
        raise UploadRejected("file_empty")
    return Received(size, digest.hexdigest())


async def inspect(path: Path, kind: str, seconds: int, memory_mb: int) -> int | None:
    """Check the content in a separate process. Returns the page count, where one exists."""
    arguments = ["-m", "app.ingestion.inspect_file", str(path), kind, str(memory_mb), str(seconds)]
    try:
        result = json.loads(await sandbox.run(arguments, seconds, memory_mb))
    except (sandbox.SandboxFailure, ValueError) as error:
        log.warning("File check stopped: %s", getattr(error, "reason", "no_answer"))
        raise UploadRejected("file_too_complex") from None
    if "error" in result:
        raise UploadRejected(result["error"])
    return result["pages"]


async def expire_uploads(session: AsyncSession, files: FileStore) -> None:
    """Close reservations that ran out and remove whatever they left on disk. Commits."""
    stale = (
        await session.execute(
            select(DocumentVersion.id, DocumentVersion.workspace_id).where(
                DocumentVersion.state.in_(OPEN_STATES),
                DocumentVersion.upload_expires_at <= datetime.now(UTC),
            )
        )
    ).all()
    await session.commit()
    for version_id, workspace_id in stale:
        closed = await session.execute(
            update(DocumentVersion)
            .where(DocumentVersion.id == version_id, DocumentVersion.state.in_(OPEN_STATES))
            .values(state=VersionState.EXPIRED.value, error_code="upload_expired")
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        if closed.rowcount == 1:
            await files.discard(version_id)
            # Covers a crash after the file was moved but before that was recorded.
            await files.delete(storage_key(workspace_id, version_id))


async def expire_all_uploads(database: Database, files: FileStore) -> None:
    """At start-up. One workspace at a time, so row-level security stays on."""
    try:
        async with database.session(Scope(operator=True)) as session:
            workspaces = (await session.scalars(select(Workspace.id))).all()
        for workspace_id in workspaces:
            async with database.session(Scope(workspace_id=workspace_id)) as session:
                await expire_uploads(session, files)
    except (SQLAlchemyError, OSError) as error:
        # Housekeeping must not stop the app, for example before the first migration.
        log.warning("Upload clean-up skipped: %s", type(error).__name__)
