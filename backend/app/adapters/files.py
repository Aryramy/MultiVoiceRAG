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

    def tables_path(self, key: str) -> Path:
        """Where the tables of a stored spreadsheet are, or will be written (app.ingestion.tabular).
        One SQLite file for each version, never in the app's own database. `delete` removes it with
        the file it was made from."""


class LocalFileStore:
    def __init__(self, folder: Path) -> None:
        self._quarantine = folder / "quarantine"
        self._files = folder / "files"
        self._tables = folder / "tables"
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
        # The tables first: they are only found through the file's key. The other two are what a
        # crash can leave of them.
        tables = self.tables_path(key)
        left = [tables.with_name(tables.name + end) for end in ("", ".raw", ".new")]

        def remove() -> None:
            for path in (*left, self._path(key)):
                path.unlink(missing_ok=True)

        await asyncio.to_thread(remove)

    def local_path(self, key: str) -> Path:
        return self._path(key)

    def tables_path(self, key: str) -> Path:
        path = self._path(key)
        return self._tables / path.parent.name / f"doc_{path.name}.sqlite"


def build_files(settings: Settings) -> FileStore:
    return LocalFileStore(settings.data_dir / "documents")
