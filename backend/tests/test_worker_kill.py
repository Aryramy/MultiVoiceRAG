"""Kill the real worker process in the middle of a file, start it again, and check that no
page or vector is lost or doubled.

The whole process tree is killed: on Windows the .venv Python starts the real one, and the
worker starts a parser in the sandbox. Every process must be gone before Qdrant is opened here,
because embedded Qdrant allows one process, and before files are deleted, because Windows
locks open files. SQLite only: the worker process needs a database file it can open itself.
"""

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest
from sqlalchemy import select

from app.adapters.embeddings import build_embedder, current_space
from app.adapters.files import build_files, storage_key
from app.adapters.vector_store import VectorStore
from app.db.models import Chunk, IngestionJob, Page
from app.db.session import Database, Scope
from app.ingestion.chunking import passages
from app.ingestion.parse_file import extract
from app.ingestion.quality import Quality, assess
from tests import samples
from tests.conftest import MASTER_KEY, Settings
from tests.ingestion_support import delete_and_confirm, new_workspace, queue_file

KILLS = 2
TIMEOUT = 180


def start_worker(settings: Settings, log: Path) -> subprocess.Popen:
    environment = {
        key: os.environ[key] for key in ("SYSTEMROOT", "PATH", "TEMP", "TMP") if key in os.environ
    }
    environment |= {
        # Everything the child needs, so nothing comes from a local .env file.
        "VR_DEPLOYMENT_MODE": "local",
        "VR_DATA_DIR": str(settings.data_dir),
        "VR_DATABASE_URL": settings.database_url,
        "VR_MASTER_KEY": MASTER_KEY,
        "VR_SECRET_KEY": "test-secret-key-for-reset-links-only",
        "VR_VECTOR_STORE_URL": "",
        "VR_EMBEDDING_BACKEND": "fake",
        "VR_INGESTION_BATCH_PAGES": "2",
        "VR_INGESTION_LEASE_SECONDS": "3",
        "VR_INGESTION_POLL_SECONDS": "0.2",
    }
    with log.open("ab") as output:
        return subprocess.Popen(  # noqa: S603 - fixed program and arguments
            [sys.executable, "-I", "-m", "app.ingestion.worker"],
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=output,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )


def kill_tree(process: subprocess.Popen) -> int:
    """Kill the worker and everything it started. Returns how many processes there were."""
    tree = [psutil.Process(process.pid)]
    try:
        tree += tree[0].children(recursive=True)
    except psutil.NoSuchProcess:
        pass
    if sys.platform == "win32":
        subprocess.run(  # noqa: S603, S607 - Windows' own tool, fixed arguments
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            capture_output=True,
            check=False,
        )
    for member in tree:
        try:
            member.kill()
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs(tree, timeout=15)
    assert not alive, f"still running: {[p.pid for p in alive]}"
    process.wait(timeout=15)
    return len(tree)


async def job_of(database: Database, workspace_id) -> IngestionJob:
    async with database.session(Scope(workspace_id)) as session:
        return await session.scalar(select(IngestionJob))


async def wait_for(database, workspace_id, ready, worker, log) -> IngestionJob:
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        job = await job_of(database, workspace_id)
        if ready(job):
            return job
        if worker.poll() is not None:
            pytest.fail(f"worker stopped by itself:\n{log.read_text(errors='replace')[-2000:]}")
        await asyncio.sleep(0.05)
    pytest.fail(f"timed out:\n{log.read_text(errors='replace')[-2000:]}")


def expected_passages(path: Path) -> list[tuple[int, int, str]]:
    """What an uninterrupted run must store: computed here, without the worker."""
    _, items = extract(path, "txt", 1, 1000)
    return [
        (item["number"], passage.ordinal, passage.text)
        for item in items
        if assess(item["text"]) is Quality.GOOD
        for passage in passages(item["text"])
    ]


async def test_killing_the_worker_mid_file_loses_and_doubles_nothing(
    db_kind, own_database, tmp_path
):
    if db_kind != "sqlite":
        pytest.skip("The worker process opens its own SQLite file")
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
    log = tmp_path / "worker.log"
    workspace_id = await new_workspace(database)
    text = samples.long_text(100_000)
    _, version_id = await queue_file(database, files, workspace_id, text.encode(), "txt")
    stored_file = files.local_path(storage_key(workspace_id, version_id))

    kill_points, tree_sizes = [], []
    worker = None
    try:
        for kill in range(KILLS):
            worker = start_worker(settings, log)
            # Somewhere in the middle, a different place each time.
            target = 4 + 6 * kill
            job = await wait_for(
                database,
                workspace_id,
                lambda j, t=target: j.state == "running" and j.next_page >= t,
                worker,
                log,
            )
            tree_sizes.append(kill_tree(worker))
            after = await job_of(database, workspace_id)
            assert after.state == "running" and after.next_page <= after.total_pages
            kill_points.append(after.next_page)
        worker = start_worker(settings, log)
        job = await wait_for(database, workspace_id, lambda j: j.state != "running", worker, log)
        tree_sizes.append(kill_tree(worker))
        worker = None
    finally:
        if worker is not None and worker.poll() is None:
            kill_tree(worker)

    assert (job.state, job.error_code) == ("done", None), log.read_text(errors="replace")[-2000:]
    assert job.attempts == KILLS + 1
    assert kill_points == sorted(kill_points) and kill_points[0] > 1
    if sys.platform == "win32":
        # The .venv launcher and the real Python at least, so killing one alone is not enough.
        assert min(tree_sizes) >= 2
    print(f"killed at pages {kill_points}, process trees of {tree_sizes}")

    vectors = VectorStore(path=settings.data_dir / "qdrant")
    try:
        async with database.session(Scope(workspace_id)) as session:
            pages = (await session.scalars(select(Page).order_by(Page.page_number))).all()
            chunks = (
                await session.scalars(select(Chunk).order_by(Chunk.page_start, Chunk.ordinal))
            ).all()
            space = await current_space(session, build_embedder(settings))
        points = await vectors.point_ids(workspace_id, space, version_id)
    finally:
        await vectors.close()
        await database.close()

    assert [p.page_number for p in pages] == list(range(1, job.total_pages + 1))
    assert "".join(p.text for p in pages) == text
    assert [(c.page_start, c.ordinal, c.text) for c in chunks] == expected_passages(stored_file)
    # Every vector belongs to a saved passage, and every passage has exactly one vector.
    assert sorted(points) == sorted(c.vector_id for c in chunks)
    assert len(set(points)) == len(points)

    paths = [settings.data_dir, log]
    paths += [database_file.with_name(database_file.name + end) for end in ("", "-wal", "-shm")]
    delete_and_confirm(*paths)
