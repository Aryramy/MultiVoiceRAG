"""The ingestion worker and the vector store, end to end. Runs on both databases.

Every test here uses the `ingestion` fixture, which afterwards deletes the test's Qdrant folder
and, on SQLite, its own database file, and fails if Windows refuses.
"""

import asyncio
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, update

from app.adapters.embeddings import current_space
from app.adapters.vector_store import (
    DimensionMismatch,
    Point,
    VectorAccessError,
    VectorStore,
    vector_id,
)
from app.core.config import Settings
from app.db.models import Chunk, Document, EmbeddingSpace, IngestionJob, Page, Role
from app.db.session import Scope
from app.ingestion import worker as worker_module
from app.main import create_app
from tests import samples
from tests.conftest import MASTER_KEY, ORIGIN, World
from tests.ingestion_support import (
    delete_and_confirm,
    job_and_version,
    new_workspace,
    queue_file,
)

ENGLISH_PAGE = "The clinic opens at eight in the morning from Sunday to Thursday. " * 3


async def run_all(ingestion, workspace_id) -> None:
    while await ingestion.worker.run_workspace(workspace_id):
        pass


async def search(ingestion, workspace_id, text: str, role: Role = Role.ADMIN):
    async with ingestion.database.session(Scope(workspace_id)) as session:
        space = await current_space(session, ingestion.worker.embedder)
        vector = (await ingestion.worker.embedder.embed([text]))[0]
        return await ingestion.vectors.search(
            session, workspace_id=workspace_id, role=role, space=space, vector=vector
        )


async def stored(ingestion, workspace_id, version_id):
    """Pages and chunks in the database, and every point in Qdrant, for one version."""
    async with ingestion.database.session(Scope(workspace_id)) as session:
        pages = (
            await session.scalars(
                select(Page).where(Page.version_id == version_id).order_by(Page.page_number)
            )
        ).all()
        chunks = (await session.scalars(select(Chunk).where(Chunk.version_id == version_id))).all()
        space = await current_space(session, ingestion.worker.embedder)
    points = await ingestion.vectors.point_ids(workspace_id, space, version_id)
    return pages, chunks, points


# A whole file


async def test_text_file_becomes_searchable(ingestion):
    workspace_id = await new_workspace(ingestion.database)
    text = samples.long_text(12_000)
    document_id, version_id = await queue_file(
        ingestion.database, ingestion.files, workspace_id, text.encode(), "txt"
    )
    await run_all(ingestion, workspace_id)

    job, version = await job_and_version(ingestion.database, workspace_id, version_id)
    assert (job.state, job.error_code, job.lease_token) == ("done", None, None)
    assert (version.state, version.language) == ("searchable", "mixed")
    assert version.page_count == job.total_pages == job.next_page - 1 >= 3
    pages, chunks, points = await stored(ingestion, workspace_id, version_id)
    assert [p.page_number for p in pages] == list(range(1, version.page_count + 1))
    assert "".join(p.text for p in pages) == text
    assert {p.quality for p in pages} == {"good"}
    assert sorted(points) == sorted(c.vector_id for c in chunks)
    assert all(c.normalised_text and c.text in pages[c.page_start - 1].text for c in chunks)

    hits = await search(ingestion, workspace_id, samples.SENTENCES[3])
    assert hits and {h.document_id for h in hits} == {document_id}
    assert samples.SENTENCES[3] in hits[0].chunk.text


@pytest.mark.parametrize(
    ("kind", "content"),
    [
        ("pdf", samples.text_pdf([[(72, 700, "first page words")], [(72, 700, "مرحبا بالعالم")]])),
        ("docx", samples.word("<w:p><w:r><w:t>Hello from Word</w:t></w:r></w:p>")),
        ("md", b"# Opening hours\n\nSunday to Thursday.\n"),
    ],
)
async def test_every_kind_is_processed(ingestion, kind, content):
    workspace_id = await new_workspace(ingestion.database)
    _, version_id = await queue_file(
        ingestion.database, ingestion.files, workspace_id, content, kind
    )
    await run_all(ingestion, workspace_id)
    _, version = await job_and_version(ingestion.database, workspace_id, version_id)
    assert version.state == "searchable"


async def test_search_respects_role_and_workspace(ingestion):
    workspace_id = await new_workspace(ingestion.database)
    other_workspace = await new_workspace(ingestion.database)
    text = ENGLISH_PAGE.encode()
    for visibility in ("public", "internal", "admin_only"):
        await queue_file(ingestion.database, ingestion.files, workspace_id, text, "txt", visibility)
    await run_all(ingestion, workspace_id)

    async def visible(role):
        hits = await search(ingestion, workspace_id, "clinic opens", role)
        async with ingestion.database.session(Scope(workspace_id)) as session:
            documents = {d.id: d.visibility for d in await session.scalars(select(Document))}
        return {documents[h.document_id] for h in hits}

    assert await visible(Role.ADMIN) == {"public", "internal", "admin_only"}
    assert await visible(Role.STAFF) == {"public", "internal"}
    assert await visible(Role.CLIENT) == {"public"}
    assert await search(ingestion, other_workspace, "clinic opens") == []


async def test_search_refuses_missing_or_mismatched_scope(ingestion):
    workspace_id = await new_workspace(ingestion.database)
    async with ingestion.database.session(Scope(workspace_id)) as session:
        space = await current_space(session, ingestion.worker.embedder)
        vector = [1.0] + [0.0] * (space.embedding_dim - 1)
        common = {"space": space, "vector": vector}
        with pytest.raises(VectorAccessError):
            await ingestion.vectors.search(session, workspace_id=None, role=Role.ADMIN, **common)
        with pytest.raises(VectorAccessError):
            await ingestion.vectors.search(session, workspace_id=workspace_id, role=None, **common)
        with pytest.raises(VectorAccessError):
            await ingestion.vectors.search(
                session, workspace_id=uuid.uuid4(), role=Role.ADMIN, **common
            )
        with pytest.raises(DimensionMismatch):
            await ingestion.vectors.search(
                session, workspace_id=workspace_id, role=Role.ADMIN, space=space, vector=[1.0]
            )
    with pytest.raises(VectorAccessError):
        await ingestion.vectors.remove_pages(None, space, uuid.uuid4(), 1, 2, 1)


# Never half a version


async def test_partly_processed_version_is_never_found(ingestion):
    """While a replacement is half done, only the complete old version is searchable."""
    workspace_id = await new_workspace(ingestion.database)
    old_text = samples.long_text(9_000)
    document_id, old_id = await queue_file(
        ingestion.database, ingestion.files, workspace_id, old_text.encode(), "txt"
    )
    await run_all(ingestion, workspace_id)
    _, new_id = await queue_file(
        ingestion.database,
        ingestion.files,
        workspace_id,
        old_text.replace("clinic", "hospital").encode(),
        "txt",
        document_id=document_id,
    )
    assert await ingestion.worker.run_workspace(workspace_id, max_batches=1)
    _, partial = await job_and_version(ingestion.database, workspace_id, new_id)
    _, chunks, points = await stored(ingestion, workspace_id, new_id)
    assert partial.state == "processing" and chunks and points

    hits = await search(ingestion, workspace_id, "hospital opens weekdays")
    assert hits and {h.chunk.version_id for h in hits} == {old_id}

    # Its lease is still held, as after a crash: let it run out, then finish.
    async with ingestion.database.session(Scope(workspace_id)) as session:
        await session.execute(
            update(IngestionJob).values(lease_expires_at=datetime(2020, 1, 1, tzinfo=UTC))
        )
        await session.commit()
    await run_all(ingestion, workspace_id)
    _, old = await job_and_version(ingestion.database, workspace_id, old_id)
    _, new = await job_and_version(ingestion.database, workspace_id, new_id)
    assert (old.state, new.state) == ("superseded", "searchable")
    hits = await search(ingestion, workspace_id, "hospital opens weekdays")
    assert hits and {h.chunk.version_id for h in hits} == {new_id}


# Crashes, retries and limits


async def test_crash_between_vectors_and_save_loses_and_doubles_nothing(ingestion, monkeypatch):
    workspace_id = await new_workspace(ingestion.database)
    text = samples.long_text(12_000)
    _, version_id = await queue_file(
        ingestion.database, ingestion.files, workspace_id, text.encode(), "txt"
    )
    real_fenced, calls = worker_module.fenced, 0

    def crashing_fenced(session, lease, seconds, **changes):
        nonlocal calls
        calls += 1
        # Call 1 marks the start; call 3 would save the second batch, after its vectors.
        if calls == 3:
            raise RuntimeError("simulated crash")
        return real_fenced(session, lease, seconds, **changes)

    monkeypatch.setattr(worker_module, "fenced", crashing_fenced)
    with pytest.raises(RuntimeError, match="simulated crash"):
        await ingestion.worker.run_workspace(workspace_id)
    monkeypatch.setattr(worker_module, "fenced", real_fenced)
    _, chunks, points = await stored(ingestion, workspace_id, version_id)
    assert len(points) > len(chunks), "the crashed batch left points with no saved chunks"

    async with ingestion.database.session(Scope(workspace_id)) as session:
        await session.execute(
            update(IngestionJob).values(lease_expires_at=datetime(2020, 1, 1, tzinfo=UTC))
        )
        await session.commit()
    await run_all(ingestion, workspace_id)
    job, version = await job_and_version(ingestion.database, workspace_id, version_id)
    pages, chunks, points = await stored(ingestion, workspace_id, version_id)
    assert (version.state, job.attempts) == ("searchable", 2)
    assert [p.page_number for p in pages] == list(range(1, version.page_count + 1))
    assert "".join(p.text for p in pages) == text
    assert sorted(points) == sorted(c.vector_id for c in chunks)


async def test_a_stalled_older_attempt_cannot_remove_newer_points(ingestion):
    workspace_id = await new_workspace(ingestion.database)
    async with ingestion.database.session(Scope(workspace_id)) as session:
        space = await current_space(session, ingestion.worker.embedder)
    version = uuid.uuid4()

    def point(attempt: int) -> Point:
        return Point(
            vector_id(version, 1, 0, attempt),
            [1.0] + [0.0] * (space.embedding_dim - 1),
            uuid.uuid4(),
            version,
            "internal",
            1,
            1,
            attempt,
        )

    await ingestion.vectors.write(workspace_id, space, [point(1), point(2)])
    await ingestion.vectors.remove_pages(workspace_id, space, version, 1, 1, attempt=1)
    assert await ingestion.vectors.point_ids(workspace_id, space, version) == [
        vector_id(version, 1, 0, 2)
    ]
    await ingestion.vectors.remove_pages(workspace_id, space, version, 1, 1, attempt=2)
    assert await ingestion.vectors.point_ids(workspace_id, space, version) == []


async def test_attempts_are_limited(ingestion):
    workspace_id = await new_workspace(ingestion.database)
    _, version_id = await queue_file(
        ingestion.database, ingestion.files, workspace_id, ENGLISH_PAGE.encode(), "txt"
    )
    async with ingestion.database.session(Scope(workspace_id)) as session:
        # As if the worker had been killed this many times already.
        await session.execute(
            update(IngestionJob).values(attempts=ingestion.settings.ingestion_max_attempts)
        )
        await session.commit()
    await run_all(ingestion, workspace_id)
    job, version = await job_and_version(ingestion.database, workspace_id, version_id)
    assert (job.state, job.error_code, version.state) == ("failed", "too_many_attempts", "failed")


async def test_unreadable_file_fails_with_its_reason(ingestion):
    workspace_id = await new_workspace(ingestion.database)
    _, version_id = await queue_file(
        ingestion.database, ingestion.files, workspace_id, "مرحبا".encode("cp1256"), "txt"
    )
    await run_all(ingestion, workspace_id)
    job, version = await job_and_version(ingestion.database, workspace_id, version_id)
    assert (job.state, version.state, version.error_code) == ("failed", "failed", "text_encoding")


# Pages that need OCR


@pytest.mark.parametrize(
    ("kind", "content", "flagged"),
    [
        ("txt", "ﻣﺮﺣﺒﺎ ﺑﺎﻟﻌﺎﻟﻢ ﻭﺍﻫﻼ ﺑﻜﻢ ﻓﻲ ﺍﻟﻌﻴﺎﺩﺓ".encode(), "presentation_forms"),
        (
            "pdf",
            samples.text_pdf(
                [
                    [(72, 700, ENGLISH_PAGE[:60])],
                    [(72, 700, "ذهب الطالب إلى المدرسة في الصباح الباكر مع صديقه")],
                ],
                visual_arabic=False,
            ),
            "reversed_arabic",
        ),
    ],
)
async def test_flagged_page_pauses_the_job_and_stays_unsearchable(
    ingestion, kind, content, flagged
):
    workspace_id = await new_workspace(ingestion.database)
    _, version_id = await queue_file(
        ingestion.database, ingestion.files, workspace_id, content, kind
    )
    await run_all(ingestion, workspace_id)

    job, version = await job_and_version(ingestion.database, workspace_id, version_id)
    assert (job.state, job.error_code, job.lease_token) == ("paused", "ocr_needed", None)
    assert (version.state, version.published_at) == ("awaiting_ocr", None)
    pages, chunks, points = await stored(ingestion, workspace_id, version_id)
    bad = [p for p in pages if p.quality == flagged]
    assert len(bad) == 1 and bad[0].source == "skipped"
    assert not [c for c in chunks if c.page_start == bad[0].page_number]
    assert sorted(points) == sorted(c.vector_id for c in chunks)
    assert await search(ingestion, workspace_id, "clinic opens morning") == []
    # Paused jobs are not picked up again by themselves.
    assert not await ingestion.worker.run_workspace(workspace_id)


# The API process


async def test_the_api_runs_the_worker_for_its_uploads(db_kind, own_database, tmp_path):
    """Upload through the API with its start-up and shut-down running, as on the laptop."""
    if db_kind != "sqlite":
        pytest.skip("Its worker would also take other tests' jobs from the shared database")
    url, database_file = own_database
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "api",
        database_url=url,
        master_key=MASTER_KEY,
        secret_key="test-secret-key-for-reset-links-only",
        web_origins=[ORIGIN],
        attempts_per_address=10_000,
        ingestion_poll_seconds=0.1,
    )
    app = create_app(settings)
    world = World(app, settings)
    try:
        async with app.router.lifespan_context(app):
            workspace_id, boss = await world.workspace(await world.operator())
            base = f"/api/workspaces/{workspace_id}/documents"
            made = await boss.http.post(
                base,
                json={"file_name": "hours.txt", "visibility": "public", "no_patient_data": True},
            )
            ids = made.json()
            address = f"{base}/{ids['document_id']}/versions/{ids['version_id']}/file"
            answer = await boss.http.put(address, content=ENGLISH_PAGE.encode())
            assert answer.json()["state"] == "queued"
            document = f"{base}/{ids['document_id']}"
            async with asyncio.timeout(60):
                while (await boss.http.get(document)).json()["state"] != "searchable":  # noqa: ASYNC110
                    await asyncio.sleep(0.1)
    finally:
        for person in world.people:
            await person.http.aclose()
    # Shutting down closed Qdrant and the database, so their files can go.
    delete_and_confirm(
        settings.data_dir / "qdrant",
        *(database_file.with_name(database_file.name + end) for end in ("", "-wal", "-shm")),
    )


# Embedding spaces


async def test_a_collection_with_another_dimension_is_refused(ingestion, tmp_path):
    space = EmbeddingSpace(
        id=uuid.uuid4(),
        embedding_provider="fake",
        embedding_model="x",
        embedding_dim=4,
        collection_version=2,
    )
    workspace_id = uuid.uuid4()
    store = VectorStore(path=tmp_path / "own-qdrant")
    try:
        await store.prepare(space, workspace_id)
        point = Point(uuid.uuid4(), [1.0, 0.0], uuid.uuid4(), uuid.uuid4(), "public", 1, 1, 1)
        with pytest.raises(DimensionMismatch):
            await store.write(workspace_id, space, [point])
        await store.close()
        changed = EmbeddingSpace(
            id=space.id,
            embedding_provider="fake",
            embedding_model="x",
            embedding_dim=8,
            collection_version=2,
        )
        with pytest.raises(DimensionMismatch):
            await store.prepare(changed, workspace_id)
        old = EmbeddingSpace(
            id=uuid.uuid4(),
            embedding_provider="fake",
            embedding_model="x",
            embedding_dim=4,
            collection_version=1,
        )
        fits = Point(uuid.uuid4(), [1.0, 0, 0, 0], uuid.uuid4(), uuid.uuid4(), "public", 1, 1, 1)
        with pytest.raises(VectorAccessError):
            await store.write(workspace_id, old, [fits])
    finally:
        await store.close()
    delete_and_confirm(tmp_path / "own-qdrant")
