"""Moving passages to a new embedding space, and removing conversations past retention."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.adapters.embeddings import FakeEmbedder, current_space
from app.db.models import (
    ChatSettings,
    Chunk,
    Conversation,
    DocumentVersion,
    Message,
    Role,
    User,
)
from app.db.session import Scope
from app.ingestion import parsing
from app.ingestion import worker as ingestion_worker
from app.ingestion.chunking import passages
from app.ingestion.reindex import reindex
from app.ingestion.reread import reread
from app.rag import retention
from app.rag.search import find
from tests import passage_set, sentence_cut, table_set
from tests.ingestion_support import new_workspace, queue_file
from tests.test_worker import ENGLISH_PAGE, run_all


class NewModel(FakeEmbedder):
    """Another model: its vectors live in a space of their own."""

    model = "hashed-words-2"


async def test_reindex_moves_passages_to_the_new_space_once(ingestion):
    database, vectors = ingestion.database, ingestion.vectors
    workspace_id = await new_workspace(database)
    _, version_id = await queue_file(
        database, ingestion.files, workspace_id, ENGLISH_PAGE.encode(), "txt"
    )
    await run_all(ingestion, workspace_id)
    # A second workspace that must stay where it is. The database may hold many others, as
    # the PostgreSQL one is shared by the whole test session, so only this one is asked for.
    other_id = await new_workspace(database)
    _, other_version = await queue_file(
        database, ingestion.files, other_id, ENGLISH_PAGE.encode(), "txt"
    )
    await run_all(ingestion, other_id)
    async with database.session(Scope(workspace_id)) as session:
        old = await current_space(session, ingestion.worker.embedder)
    assert await vectors.point_ids(workspace_id, old, version_id)
    assert await vectors.point_ids(other_id, old, other_version)

    embedder = NewModel()
    moved = await reindex(database, vectors, embedder, workspace_id=workspace_id)
    assert moved.versions == 1 and moved.passages >= 1
    async with database.session(Scope(other_id)) as session:
        untouched = await session.scalar(
            select(DocumentVersion).where(DocumentVersion.id == other_version)
        )
        assert untouched.embedding_space_id == old.id
    assert await vectors.point_ids(other_id, old, other_version)
    async with database.session(Scope(workspace_id)) as session:
        new = await current_space(session, embedder)
        version = await session.scalar(
            select(DocumentVersion).where(DocumentVersion.id == version_id)
        )
        assert version.embedding_space_id == new.id
        hits = await find(
            session,
            vectors,
            embedder,
            workspace_id=workspace_id,
            role=Role.ADMIN,
            question="When does the clinic open?",
        )
    assert hits and "clinic opens" in hits[0].chunk.text
    assert await vectors.point_ids(workspace_id, old, version_id) == []

    again = await reindex(database, vectors, embedder, workspace_id=workspace_id)
    assert (again.versions, again.passages) == (0, 0)

    # The other workspace is moved only when asked for, and then exactly once.
    other = await reindex(database, vectors, embedder, workspace_id=other_id)
    assert other.versions == 1
    assert await vectors.point_ids(other_id, old, other_version) == []


async def test_global_reindex_moves_every_workspace_once(db_kind, ingestion):
    """The operator's command (no workspace given). Only on SQLite: each test has a database
    of its own there, while the PostgreSQL one is shared and holds other tests' workspaces."""
    if db_kind != "sqlite":
        pytest.skip("global mode would move other tests' workspaces in the shared database")
    database, vectors = ingestion.database, ingestion.vectors
    found = []
    for _ in range(3):
        workspace_id = await new_workspace(database)
        _, version_id = await queue_file(
            database, ingestion.files, workspace_id, ENGLISH_PAGE.encode(), "txt"
        )
        await run_all(ingestion, workspace_id)
        found.append((workspace_id, version_id))
    async with database.session(Scope(found[0][0])) as session:
        old = await current_space(session, ingestion.worker.embedder)

    embedder = NewModel()
    moved = await reindex(database, vectors, embedder)
    assert moved.versions == 3 and moved.passages >= 3
    for workspace_id, version_id in found:
        async with database.session(Scope(workspace_id)) as session:
            new = await current_space(session, embedder)
            version = await session.scalar(
                select(DocumentVersion).where(DocumentVersion.id == version_id)
            )
            assert version.embedding_space_id == new.id
        assert await vectors.point_ids(workspace_id, old, version_id) == []
        assert await vectors.point_ids(workspace_id, new, version_id)

    again = await reindex(database, vectors, embedder)
    assert (again.versions, again.passages) == (0, 0)


async def saved(database, workspace_id, version_id) -> list[Chunk]:
    async with database.session(Scope(workspace_id)) as session:
        return list(
            await session.scalars(
                select(Chunk)
                .where(Chunk.version_id == version_id)
                .order_by(Chunk.page_start, Chunk.ordinal)
            )
        )


async def test_reindex_cuts_saved_pages_again(ingestion, monkeypatch):
    """Documents taken in before paragraph cutting, without reading their files again."""
    database, vectors = ingestion.database, ingestion.vectors
    embedder = ingestion.worker.embedder
    monkeypatch.setattr(ingestion_worker, "passages", sentence_cut.passages)
    workspace_id, other_id = await new_workspace(database), await new_workspace(database)
    text = passage_set.text("hire")
    versions = {}
    for owner in (workspace_id, other_id):
        _, versions[owner] = await queue_file(
            database, ingestion.files, owner, text.encode(), "txt"
        )
        await run_all(ingestion, owner)
    version_id = versions[workspace_id]
    before = await saved(database, workspace_id, version_id)
    others = await saved(database, other_id, versions[other_id])
    async with database.session(Scope(workspace_id)) as session:
        space = await current_space(session, embedder)

    # Stopped after the new points were written: the old passages are all still in place.
    def stop_now():
        raise RuntimeError("stopped")

    with monkeypatch.context() as patch:
        patch.setattr("app.ingestion.reindex.delete", lambda *_: stop_now())
        with pytest.raises(RuntimeError):
            await reindex(database, vectors, embedder, workspace_id=workspace_id)
    kept = await saved(database, workspace_id, version_id)
    assert [(c.id, c.vector_id, c.text) for c in kept] == [
        (c.id, c.vector_id, c.text) for c in before
    ]
    assert {c.vector_id for c in before} < set(
        await vectors.point_ids(workspace_id, space, version_id)
    )

    moved = await reindex(database, vectors, embedder, workspace_id=workspace_id)
    after = await saved(database, workspace_id, version_id)
    assert (moved.versions, moved.recut) == (0, 1)
    assert (moved.before, moved.after) == (len(before), len(after))
    pages = {c.page_start for c in before}
    assert {c.page_start for c in after} == pages
    joined = "".join("".join(c.text for c in after).split())
    assert joined == "".join(text.split())
    # Only the points of the new passages are left, also after the run that stopped.
    points = await vectors.point_ids(workspace_id, space, version_id)
    assert sorted(points) == sorted(c.vector_id for c in after)
    # A passage that kept its text kept its id, so citations of it still open it.
    ids = {c.text: c.id for c in before}
    assert all(ids.get(c.text, c.id) == c.id for c in after)
    async with database.session(Scope(workspace_id)) as session:
        hits = await find(
            session,
            vectors,
            embedder,
            workspace_id=workspace_id,
            role=Role.ADMIN,
            question=after[3].text,
        )
    assert hits[0].chunk.id == after[3].id

    again = await reindex(database, vectors, embedder, workspace_id=workspace_id)
    assert (again.versions, again.recut) == (0, 0)
    untouched = await saved(database, other_id, versions[other_id])
    assert [(c.id, c.vector_id) for c in untouched] == [(c.id, c.vector_id) for c in others]


async def test_reindex_gives_what_a_new_upload_gives(ingestion, monkeypatch):
    database = ingestion.database
    content = passage_set.text("residence").encode()
    texts = []
    for cutter in (sentence_cut.passages, passages):
        monkeypatch.setattr(ingestion_worker, "passages", cutter)
        workspace_id = await new_workspace(database)
        _, version_id = await queue_file(database, ingestion.files, workspace_id, content, "md")
        await run_all(ingestion, workspace_id)
        await reindex(
            database, ingestion.vectors, ingestion.worker.embedder, workspace_id=workspace_id
        )
        texts.append(
            [
                (c.page_start, c.ordinal, c.text)
                for c in await saved(database, workspace_id, version_id)
            ]
        )
    assert texts[0] == texts[1]


@pytest.mark.parametrize("kind", ["pdf", "docx"])
async def test_files_read_again_give_what_a_new_upload_gives(ingestion, monkeypatch, kind):
    """Documents saved before tables were read row by row."""
    database, vectors, embedder = ingestion.database, ingestion.vectors, ingestion.worker.embedder
    content = (table_set.PDF if kind == "pdf" else table_set.DOCX).read_bytes()

    async def old_way(settings, slot, path, kind, first, last):
        total, items = await parsing.parse(settings, slot, path, kind, first, last)
        for item in items:
            # As before: no rows, and the contents lines on their page.
            item["text"] = f"{item['text']}\n{item.pop('left_out', '')}".replace("|", " ")
        return total, items

    workspace_id, fresh_id = await new_workspace(database), await new_workspace(database)
    with monkeypatch.context() as patch:
        patch.setattr(ingestion_worker, "parse", old_way)
        _, version_id = await queue_file(database, ingestion.files, workspace_id, content, kind)
        await run_all(ingestion, workspace_id)
    _, fresh = await queue_file(database, ingestion.files, fresh_id, content, kind)
    await run_all(ingestion, fresh_id)
    wanted = [(c.page_start, c.ordinal, c.text) for c in await saved(database, fresh_id, fresh)]
    before = [c.text for c in await saved(database, workspace_id, version_id)]
    assert before != [text for _, _, text in wanted]

    # Without the files, the saved text is all there is.
    await reindex(database, vectors, embedder, workspace_id=workspace_id)
    assert before == [c.text for c in await saved(database, workspace_id, version_id)]

    settings = ingestion.worker.settings
    read = await reread(database, ingestion.files, settings, workspace_id)
    assert (read.versions, read.left) == (1, 0) and read.pages > 1
    await reindex(database, vectors, embedder, workspace_id=workspace_id)
    after = await saved(database, workspace_id, version_id)
    assert [(c.page_start, c.ordinal, c.text) for c in after] == wanted
    async with database.session(Scope(workspace_id)) as session:
        space = await current_space(session, embedder)
    points = await vectors.point_ids(workspace_id, space, version_id)
    assert sorted(points) == sorted(c.vector_id for c in after)

    again = await reread(database, ingestion.files, settings, workspace_id)
    assert (again.versions, again.pages, again.left) == (0, 0, 0)


async def test_a_file_whose_pages_no_longer_fit_is_left_as_it_is(ingestion):
    database = ingestion.database
    workspace_id = await new_workspace(database)
    _, version_id = await queue_file(
        database, ingestion.files, workspace_id, table_set.DOCX.read_bytes(), "docx"
    )
    await run_all(ingestion, workspace_id)
    async with database.session(Scope(workspace_id)) as session:
        version = await session.get(DocumentVersion, version_id)
        version.page_count += 1
        await session.commit()
    read = await reread(database, ingestion.files, ingestion.worker.settings, workspace_id)
    assert (read.versions, read.pages, read.left) == (0, 0, 1)


async def test_retention_removes_old_messages_and_empty_conversations(ingestion):
    database = ingestion.database
    workspace_id = await new_workspace(database)
    user_id = uuid.uuid4()
    long_ago = datetime.now(UTC) - timedelta(days=3)
    async with database.session(Scope(workspace_id, user_id, operator=True)) as session:
        session.add(
            User(
                id=user_id,
                email=f"{user_id}@example.com",
                hashed_password="x",
                is_active=True,
                is_superuser=False,
                is_verified=True,
            )
        )
        await session.commit()
    async with database.session(Scope(workspace_id, user_id)) as session:
        session.add(ChatSettings(retention_days=2))
        old = Conversation(id=uuid.uuid4(), user_id=user_id, title="old", updated_at=long_ago)
        recent = Conversation(id=uuid.uuid4(), user_id=user_id, title="recent", updated_at=long_ago)
        session.add_all([old, recent])
        await session.flush()
        session.add_all(
            [
                Message(
                    conversation_id=old.id,
                    role="user",
                    text="x",
                    language="en",
                    created_at=long_ago,
                ),
                Message(
                    conversation_id=recent.id,
                    role="user",
                    text="x",
                    language="en",
                    created_at=long_ago,
                ),
                Message(conversation_id=recent.id, role="user", text="y", language="en"),
            ]
        )
        await session.commit()

    assert await retention.sweep(database, workspace_id) == 2
    async with database.session(Scope(workspace_id)) as session:
        titles = (await session.scalars(select(Conversation.title))).all()
        texts = (await session.scalars(select(Message.text))).all()
    assert titles == ["recent"] and texts == ["y"]
    assert await retention.sweep(database, workspace_id) == 0
