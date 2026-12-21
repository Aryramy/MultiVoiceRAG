"""Uploaded files. Paths are built from generated IDs only, never from an uploaded name.

A new file waits in quarantine on local disk until it has been checked. Only then is it moved
to where the rest of the app can find it.
"""

import asyncio
import re
import uuid
from pathlib import Path
from typing import Protocol

from app.core.config import Settings

_ID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_KEY = re.compile(f"{_ID}/{_ID}")


def storage_key(workspace_id: uuid.UUID, version_id: uuid.UUID) -> str:
    return f"{workspace_id}/{version_id}"


class FileStore(Protocol):
    def quarantine_path(self, version_id: uuid.UUID) -> Path: ...

    async def discard(self, version_id: uuid.UUID) -> None:
        """Remove a quarantined file, if there is one."""

    async def accept(self, version_id: uuid.UUID, key: str) -> None:
        """Move a checked file out of quarantine in one step."""

    async def delete(self, key: str) -> None:
        """Safe to repeat."""

    def local_path(self, key: str) -> Path:
        """A stored file on local disk, for the parser. An S3 store will copy it here first."""


class LocalFileStore:
    def __init__(self, folder: Path) -> None:
        self._quarantine = folder / "quarantine"
        self._files = folder / "files"
        self._quarantine.mkdir(parents=True, exist_ok=True)

    def quarantine_path(self, version_id: uuid.UUID) -> Path:
        return self._quarantine / str(uuid.UUID(str(version_id)))

    def _path(self, key: str) -> Path:
        if not _KEY.fullmatch(key):
            raise ValueError("Not a storage key")
        return self._files / key

    async def discard(self, version_id: uuid.UUID) -> None:
        await asyncio.to_thread(self.quarantine_path(version_id).unlink, missing_ok=True)

    async def accept(self, version_id: uuid.UUID, key: str) -> None:
        source, target = self.quarantine_path(version_id), self._path(key)

        def move() -> None:
            target.parent.mkdir(parents=True, exist_ok=True)
            source.replace(target)

        await asyncio.to_thread(move)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._path(key).unlink, missing_ok=True)

    def local_path(self, key: str) -> Path:
        return self._path(key)


def build_files(settings: Settings) -> FileStore:
    return LocalFileStore(settings.data_dir / "documents")
