"""Starts the parsers (app.ingestion.parse_file, and app.ingestion.tabular for spreadsheets) in the
sandbox, for the worker and the operator's command."""

import asyncio
import json
import logging
from pathlib import Path

from app.core.config import Settings
from app.ingestion import sandbox

log = logging.getLogger(__name__)


class ParseFailed(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def parse(
    settings: Settings, slot: asyncio.Semaphore, path: Path, kind: str, first: int, last: int
) -> tuple[int, list[dict]]:
    """Total pages, and the pages from first to last. `slot` keeps it to one file at a time."""
    seconds, memory_mb = settings.file_check_seconds, settings.file_check_memory_mb
    arguments = [
        "-m",
        "app.ingestion.parse_file",
        str(path),
        kind,
        str(memory_mb),
        str(seconds),
        str(first),
        str(last),
    ]
    result = await _run(slot, arguments, seconds, memory_mb)
    return int(result["pages"]), result["items"]


async def read_tables(
    settings: Settings, slot: asyncio.Semaphore, path: Path, kind: str, target: Path
) -> tuple[int, list[dict], list[dict]]:
    """Writes the tables of a spreadsheet to `target`. Its total pages, all of them, and what each
    sheet holds."""
    seconds, memory_mb = settings.file_check_seconds, settings.file_check_memory_mb
    arguments = [
        "-m",
        "app.ingestion.tabular",
        *(str(path), kind, str(target), str(memory_mb), str(seconds)),
    ]
    result = await _run(slot, arguments, seconds, memory_mb)
    return int(result["pages"]), result["items"], result["tables"]


async def _run(slot: asyncio.Semaphore, arguments: list[str], seconds: int, memory_mb: int) -> dict:
    try:
        async with slot:
            result = json.loads(await sandbox.run(arguments, seconds, memory_mb))
    except (sandbox.SandboxFailure, ValueError) as error:
        log.warning("Parsing stopped: %s", getattr(error, "reason", "no_answer"))
        raise ParseFailed("file_too_complex") from None
    if "error" in result:
        raise ParseFailed(result["error"])
    return result
