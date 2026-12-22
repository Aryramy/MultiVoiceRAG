"""Downloads a local model's files into a folder, checking each one.

Run by hand (`python -m app.cli fetch-embedding-model`) or by the benchmark workflow, never by
the worker or the API. The addresses are fixed in `embedding_models.py`; nothing here takes an
address from a user, so this does not use the SSRF-safe client.
"""

import hashlib
import os
from collections.abc import Callable
from pathlib import Path

import httpx

from app.adapters.embedding_models import ModelSpec, RemoteFile
from app.adapters.verifier_models import VerifierSpec

CHUNK = 1024 * 1024


class DownloadFailed(Exception):
    pass


def model_folder(directory: Path, spec: ModelSpec | VerifierSpec) -> Path:
    return directory / spec.name


def is_complete(directory: Path, spec: ModelSpec | VerifierSpec) -> bool:
    """Every file is there at the right size. The hash was checked when it was downloaded."""
    folder = model_folder(directory, spec)
    return all(
        (folder / f.name).is_file() and (folder / f.name).stat().st_size == f.size
        for f in spec.files
    )


def fetch_model(
    directory: Path,
    spec: ModelSpec | VerifierSpec,
    say: Callable[[str], None] = lambda _: None,
    transport: httpx.BaseTransport | None = None,
) -> Path:
    """Downloads what is missing. A file is written under a temporary name and moved into place
    only when its size and hash match, so a stopped download never leaves a file that looks
    complete. `transport` is for tests."""
    folder = model_folder(directory, spec)
    folder.mkdir(parents=True, exist_ok=True)
    with httpx.Client(
        follow_redirects=True, timeout=httpx.Timeout(60, read=300), transport=transport
    ) as client:
        for file in spec.files:
            target = folder / file.name
            if target.is_file() and target.stat().st_size == file.size:
                say(f"Already there: {file.name}")
                continue
            say(f"Downloading {file.name} ({file.size / 1e6:.0f} MB)")
            _download(client, spec.url(file), file, target)
    return folder


def _download(client: httpx.Client, url: str, file: RemoteFile, target: Path) -> None:
    partial = target.with_name(target.name + ".part")
    digest, size = hashlib.sha256(), 0
    try:
        with client.stream("GET", url) as response, partial.open("wb") as out:
            if response.status_code != 200:
                raise DownloadFailed(f"{file.name}: the server answered {response.status_code}")
            for block in response.iter_bytes(CHUNK):
                out.write(block)
                digest.update(block)
                size += len(block)
        if size != file.size:
            raise DownloadFailed(f"{file.name}: got {size} bytes, expected {file.size}")
        if file.sha256 is not None and digest.hexdigest() != file.sha256:
            raise DownloadFailed(f"{file.name}: the hash does not match")
        os.replace(partial, target)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
