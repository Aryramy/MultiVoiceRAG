"""Moving passages to a new embedding space, and removing conversations past retention."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.adapters.embeddings import FakeEmbedder, current_space
from app.db.models import ChatSettings, Conversation, DocumentVersion, Message, Role, User
from app.db.session import Scope
from app.ingestion.reindex import reindex
from app.rag import retention
from app.rag.search import find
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
