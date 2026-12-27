"""A 1,000-page file with simulated OCR, in a worker process held to a fixed memory limit.

Runs only with VR_SCALE=1, which the "scale" workflow sets in GitHub Actions. The laptop's normal
test run skips it; `VR_SCALE_PAGES=40` makes a small run there to check the test itself.

The limit is enforced and measured in two ways. On Linux the worker, and the file parser it
starts, each run with the kernel limit RLIMIT_DATA at 512 MB, so a process that tries to hold
more fails. Afterwards the test adds the highest memory the worker held to the highest the
parser held by itself (the kernel's own high-water marks) and requires the total to stay under
512 MB. `children_mark_mb` is printed only: it repeats the worker's memory (scale_worker.py). On
Windows the kernel limit does not exist, so only the measurement applies.

The workflow keeps the vectors in a Qdrant server, as production does (VR_VECTOR_STORE_URL).
Embedded Qdrant holds them in the worker, which a file with 20,000 table rows takes past the limit.
"""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.adapters.embeddings import build_embedder, current_space
from app.adapters.files import build_files
from app.adapters.vector_store import build_vector_store
from app.core.crypto import build_box
from app.db.models import Chunk, DocumentVersion, Page
from app.db.session import Database, Scope
from app.ingestion import ocr_plan
from tests import samples
from tests.conftest import MASTER_KEY, Settings
from tests.ingestion_support import delete_and_confirm, new_workspace, ocr_ready, queue_file

pytestmark = [
    pytest.mark.scale,
    pytest.mark.skipif(os.environ.get("VR_SCALE") != "1", reason="set VR_SCALE=1"),
]

PAGES = int(os.environ.get("VR_SCALE_PAGES", "1000"))
# Fixed: this is the number the phase promises. Do not raise it to make a run pass.
MEMORY_LIMIT_MB = 512
EVERY_NTH_PAGE_IS_A_SCAN = 5
CHILD = Path(__file__).with_name("scale_worker.py")


def run_worker(settings: Settings, workspace_id) -> dict:
    environment = {
        key: os.environ[key] for key in ("SYSTEMROOT", "PATH", "TEMP", "TMP") if key in os.environ
    }
    environment |= {
        "VR_DEPLOYMENT_MODE": "local",
        "VR_DATA_DIR": str(settings.data_dir),
        "VR_DATABASE_URL": settings.database_url,
        "VR_MASTER_KEY": MASTER_KEY,
        "VR_SECRET_KEY": "test-secret-key-for-reset-links-only",
        "VR_VECTOR_STORE_URL": settings.vector_store_url,
        "VR_EMBEDDING_BACKEND": "fake",
        "VR_OCR_BACKEND": "simulated",
    }

    def limit_memory() -> None:
        import resource

        cap = MEMORY_LIMIT_MB * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_DATA, (cap, cap))

    done = subprocess.run(  # noqa: S603 - this Python and a file of ours
        [sys.executable, "-I", str(CHILD), str(workspace_id)],
        env=environment,
        capture_output=True,
        text=True,
        timeout=25 * 60,
        check=False,
        preexec_fn=limit_memory if sys.platform == "linux" else None,  # noqa: PLW1509
    )
    assert done.returncode == 0, f"worker failed:\n{done.stderr[-3000:]}"
    return json.loads(done.stdout.strip().splitlines()[-1])


def page_lines(number: int) -> list[str]:
    return [
        f"Page {number}, line {line}: the clinic opens at eight on Sunday." for line in range(25)
    ]


def total_mb(run: dict) -> float:
    # The parser runs while the worker waits, so at worst both hold their peak together.
    return run["worker_peak_mb"] + run["parser_peak_mb"]


async def test_a_thousand_page_file_with_simulated_ocr_stays_within_the_memory_limit(
    own_database, tmp_path
):
    url, database_file = own_database
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        database_url=url,
        master_key=MASTER_KEY,
        secret_key="test-secret-key-for-reset-links-only",
    )
    database = Database(url)
    files = build_files(settings)
    scans = {n for n in range(1, PAGES + 1) if n % EVERY_NTH_PAGE_IS_A_SCAN == 0}
    content = samples.scan_pdf(
        PAGES, {n: page_lines(n) for n in range(1, PAGES + 1) if n not in scans}
    )
    try:
        workspace_id = await new_workspace(database)
        await ocr_ready(database, build_box(settings), workspace_id)
        _, version_id = await queue_file(database, files, workspace_id, content, "pdf")

        # Pass one: read every page, and stop for the OCR approval.
        reading = await asyncio.to_thread(run_worker, settings, workspace_id)
        async with database.session(Scope(workspace_id)) as session:
            version = await session.scalar(select(DocumentVersion))
            assert version.state == "awaiting_ocr", version.state
            found = await ocr_plan.estimate(session, version)
            assert (found.pages, found.blocked) == (len(scans), None)
            await ocr_plan.approve(session, version_id, found.to_bill)
            await session.commit()

        # Pass two: the approved pages, read by the simulated OCR.
        scanning = await asyncio.to_thread(run_worker, settings, workspace_id)
        async with database.session(Scope(workspace_id)) as session:
            version = await session.scalar(select(DocumentVersion))
            by_source = dict(
                (
                    await session.execute(select(Page.source, func.count()).group_by(Page.source))
                ).all()
            )
            chunks = (await session.scalars(select(Chunk.vector_id))).all()
            space = await current_space(session, build_embedder(settings))
    finally:
        await database.close()

    print(
        f"\n{PAGES} pages, {len(scans)} read by simulated OCR, {len(chunks)} passages. "
        f"Pass one: {reading}. Pass two: {scanning}. Limit {MEMORY_LIMIT_MB} MB."
    )
    assert version.state == "searchable", version.state
    assert by_source == {"text": PAGES - len(scans), "ocr": len(scans)}

    # No passage is missing in the index, and none is left over. Embedded Qdrant is opened here
    # only after the workers ended.
    vectors = build_vector_store(settings)
    try:
        points = await vectors.point_ids(workspace_id, space, version_id)
    finally:
        await vectors.close()
    assert sorted(points) == sorted(chunks)

    if sys.platform == "linux":
        assert min(run["parser_readings"] for run in (reading, scanning)) > 0
    assert total_mb(reading) <= MEMORY_LIMIT_MB, reading
    assert total_mb(scanning) <= MEMORY_LIMIT_MB, scanning

    paths = [settings.data_dir]
    if database_file:
        paths += [database_file.with_name(database_file.name + end) for end in ("", "-wal", "-shm")]
    delete_and_confirm(*paths)
