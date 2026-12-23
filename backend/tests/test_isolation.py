"""One workspace must never reach another. A failure here blocks release."""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.db.models import (
    AnswerReport,
    AuditLog,
    Base,
    ChatSettings,
    Chunk,
    Citation,
    Conversation,
    DeletionLedger,
    Document,
    DocumentVersion,
    EmbeddingSpace,
    IngestionJob,
    Invitation,
    Membership,
    Message,
    OcrCache,
    OcrSettings,
    OcrUsage,
    Page,
    Preset,
    Provider,
    ProviderKey,
    Role,
    TenantMixin,
    UsageEvent,
    User,
    VoiceSession,
    VoiceSettings,
    Workspace,
)
from app.db.session import Scope, ScopeError

TENANT_MODELS = TenantMixin.__subclasses__()
# Append-only or partly frozen: the app role has no full UPDATE or DELETE on these.
RESTRICTED = {
    "audit_logs",
    "deletion_ledger",
    "messages",
    "citations",
    "answer_reports",
    "usage_events",
}
CHANGEABLE = sorted({m.__tablename__ for m in TENANT_MODELS} - RESTRICTED)


@pytest.fixture
async def two(database):
    """Workspaces A and B, each with exactly one row in every tenant table."""
    now = datetime.now(UTC)

    result = []
    for name in ("A", "B"):
        workspace_id, user_id = uuid.uuid4(), uuid.uuid4()
        async with database.session(Scope(workspace_id, user_id, operator=True)) as session:
            session.add(Workspace(id=workspace_id, name=name))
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
            await session.flush()
            session.add_all(
                [
                    Membership(user_id=user_id, role=Role.ADMIN.value),
                    Invitation(
                        email="x@example.com",
                        role=Role.CLIENT.value,
                        token_hash=uuid.uuid4().hex,
                        expires_at=now + timedelta(hours=1),
                    ),
                    AuditLog(action="test"),
                    ProviderKey(
                        provider=Provider.OPENAI.value, secret="v1:x", key_version=1, hint=""
                    ),
                    OcrCache(
                        file_sha256="0" * 64,
                        page_number=1,
                        ocr_provider="x",
                        ocr_model_version="x",
                        prompt_version="1",
                        result={},
                    ),
                    OcrUsage(month=date(2026, 12, 1)),
                    OcrSettings(provider=Provider.OPENAI.value, model="x"),
                    DeletionLedger(target_type="document", target_id=uuid.uuid4()),
                ]
            )
            document = Document(id=uuid.uuid4(), title="x", visibility="internal")
            session.add(document)
            await session.flush()
            version = DocumentVersion(
                id=uuid.uuid4(),
                document_id=document.id,
                kind="txt",
                state="queued",
                upload_expires_at=now,
            )
            session.add(version)
            await session.flush()
            session.add_all(
                [
                    Page(
                        version_id=version.id,
                        page_number=1,
                        source="text",
                        text="x",
                        content_hash="x",
                    ),
                    Chunk(
                        version_id=version.id,
                        page_start=1,
                        page_end=1,
                        ordinal=0,
                        text="x",
                        normalised_text="x",
                        vector_id=uuid.uuid4(),
                    ),
                    IngestionJob(version_id=version.id),
                ]
            )
            session.add_all(
                [
                    ChatSettings(),
                    Preset(),
                    VoiceSettings(stt_provider=Provider.OPENAI.value, stt_model="x"),
                    VoiceSession(user_id=user_id, language="en", expires_at=now, ends_at=now),
                    UsageEvent(user_id=user_id, kind="question"),
                    Conversation(id=(conversation := uuid.uuid4()), user_id=user_id, title="x"),
                ]
            )
            await session.flush()
            message = Message(
                id=uuid.uuid4(),
                conversation_id=conversation,
                role="assistant",
                text="x",
                language="en",
            )
            session.add(message)
            await session.flush()
            session.add_all(
                [
                    Citation(
                        message_id=message.id,
                        marker=1,
                        chunk_id=uuid.uuid4(),
                        document_id=document.id,
                        version_id=version.id,
                        page_start=1,
                        page_end=1,
                    ),
                    AnswerReport(message_id=message.id, reporter_id=user_id, reason="wrong"),
                ]
            )
            await session.commit()
        result.append(Scope(workspace_id, user_id))
    return result


# Layer 1: filters in the app, on both databases


@pytest.mark.parametrize("model", TENANT_MODELS)
async def test_reads_stay_in_the_workspace(database, two, model):
    a, b = two
    async with database.session(a) as session:
        rows = (await session.scalars(select(model))).all()
        assert [r.workspace_id for r in rows] == [a.workspace_id]
        assert not (
            await session.scalars(select(model).where(model.workspace_id == b.workspace_id))
        ).all()
        assert await session.scalar(select(func.count()).select_from(model)) == 1


async def test_lookup_by_id_and_joins_stay_in_the_workspace(database, two):
    a, b = two
    async with database.session(b) as session:
        other = await session.scalar(select(Membership.id))
    async with database.session(a) as session:
        assert await session.get(Membership, other) is None
        assert await session.get(Workspace, b.workspace_id) is None
        joined = await session.execute(
            select(User.id, Membership.id).join(Membership, Membership.user_id == User.id)
        )
        assert [row[0] for row in joined] == [a.user_id]


@pytest.mark.parametrize("model", [Membership, Invitation])
async def test_bulk_changes_stay_in_the_workspace(database, two, model):
    a, b = two
    async with database.session(a) as session:
        target = model.workspace_id == b.workspace_id
        changed = await session.execute(update(model).where(target).values(role="staff"))
        assert changed.rowcount == 0
        assert (await session.execute(delete(model).where(target))).rowcount == 0
        await session.execute(delete(model))
        await session.commit()
    async with database.session(b) as session:
        assert len((await session.scalars(select(model))).all()) == 1


async def test_rows_cannot_be_added_to_or_moved_to_another_workspace(database, two):
    a, b = two
    async with database.session(a) as session:
        session.add(AuditLog(workspace_id=b.workspace_id, action="forged"))
        with pytest.raises(ScopeError):
            await session.commit()
    async with database.session(a) as session:
        row = await session.scalar(select(Invitation))
        row.workspace_id = b.workspace_id
        with pytest.raises(ScopeError):
            await session.commit()
    async with database.session(a) as session:
        with pytest.raises(ScopeError):
            await session.execute(
                insert(AuditLog).values(workspace_id=b.workspace_id, action="forged")
            )


@pytest.mark.parametrize("model", TENANT_MODELS)
async def test_no_workspace_means_an_error_not_everything(database, two, model):
    async with database.session() as session:
        with pytest.raises(ScopeError):
            await session.scalars(select(model))


async def test_user_without_a_workspace_sees_only_their_own_memberships(database, two):
    a, _ = two
    async with database.session(Scope(user_id=a.user_id)) as session:
        assert [m.user_id for m in await session.scalars(select(Membership))] == [a.user_id]
        assert [w.id for w in await session.scalars(select(Workspace))] == [a.workspace_id]
        with pytest.raises(ScopeError):
            await session.scalars(select(AuditLog))


async def test_only_an_operator_changes_workspaces(database, two):
    a, _ = two
    async with database.session(a) as session:
        session.add(Workspace(name="extra"))
        with pytest.raises(ScopeError):
            await session.commit()


async def test_pooled_connections_do_not_keep_the_last_workspace(database, two):
    a, b = two
    for scope in (a, b, a):
        async with database.session(scope) as session:
            assert [w.id for w in await session.scalars(select(Workspace))] == [scope.workspace_id]


async def test_rows_cannot_hang_from_another_workspaces_parent(database, two):
    a, b = two
    async with database.session(b) as session:
        document = await session.scalar(select(Document.id))
        version = await session.scalar(select(DocumentVersion.id))
    children = [
        DocumentVersion(
            document_id=document, kind="txt", state="queued", upload_expires_at=datetime.now(UTC)
        ),
        Page(version_id=version, page_number=9, source="text", text="x", content_hash="x"),
        Chunk(
            version_id=version,
            page_start=9,
            page_end=9,
            ordinal=0,
            text="x",
            normalised_text="x",
            vector_id=uuid.uuid4(),
        ),
    ]
    for child in children:
        async with database.session(a) as session:
            session.add(child)
            with pytest.raises(IntegrityError):
                await session.commit()


async def test_only_one_version_is_searchable_and_it_names_its_vector_space(database, two):
    a, _ = two
    async with database.session(a) as session:
        first = await session.scalar(select(DocumentVersion))
        first.state = "searchable"
        with pytest.raises(IntegrityError):
            await session.commit()
    async with database.session(a) as session:
        space = EmbeddingSpace(
            id=uuid.uuid4(),
            embedding_provider="fake",
            embedding_model=uuid.uuid4().hex,
            embedding_dim=8,
            collection_version=1,
        )
        session.add(space)
        await session.flush()
        first = await session.scalar(select(DocumentVersion))
        first.state, first.embedding_space_id = "searchable", space.id
        first.published_at = datetime.now(UTC)
        await session.commit()
        session.add(
            DocumentVersion(
                document_id=first.document_id,
                kind="txt",
                state="searchable",
                upload_expires_at=datetime.now(UTC),
                published_at=datetime.now(UTC),
                embedding_space_id=space.id,
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()


async def test_same_vector_space_is_stored_once(database, two):
    model = uuid.uuid4().hex
    for expected_failure in (False, True):
        async with database.session(two[0]) as session:
            session.add(
                EmbeddingSpace(
                    embedding_provider="fake",
                    embedding_model=model,
                    embedding_dim=8,
                    collection_version=1,
                )
            )
            if expected_failure:
                with pytest.raises(IntegrityError):
                    await session.commit()
            else:
                await session.commit()


# Layer 2: PostgreSQL alone. Raw SQL skips every filter in the app.


@pytest.mark.postgres
async def test_postgres_blocks_access_without_app_filters(database, two):
    a, b = two
    other = {"other": b.workspace_id}
    async with database.session(a) as session:
        for table in (m.__tablename__ for m in TENANT_MODELS):
            rows = await session.execute(text(f"SELECT workspace_id FROM {table}"))
            assert {r[0] for r in rows} == {a.workspace_id}, table
        assert (await session.execute(text("SELECT id FROM workspaces"))).all() == [
            (a.workspace_id,)
        ]
        for statement in (
            *(f"UPDATE {t} SET id = id WHERE workspace_id = :other" for t in CHANGEABLE),
            *(f"DELETE FROM {t} WHERE workspace_id = :other" for t in CHANGEABLE),
            "UPDATE deletion_ledger SET attempts = 9 WHERE workspace_id = :other",
            "UPDATE workspaces SET name = 'taken' WHERE id = :other",
        ):
            assert (await session.execute(text(statement), other)).rowcount == 0, statement


@pytest.mark.postgres
@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO audit_logs (id, workspace_id, action, created_at)"
        " VALUES (gen_random_uuid(), :other, 'forged', now())",
        "UPDATE invitations SET workspace_id = :other",
        "INSERT INTO workspaces (id, name, created_at) VALUES (gen_random_uuid(), 'x', now())",
        "UPDATE audit_logs SET action = 'hidden'",
        "DELETE FROM audit_logs",
        "DELETE FROM deletion_ledger",
        "UPDATE deletion_ledger SET target_id = gen_random_uuid()",
        "UPDATE deletion_ledger SET storage_key = 'x'",
        "UPDATE deletion_ledger SET workspace_id = :other",
        "UPDATE documents SET workspace_id = :other",
        "UPDATE embedding_spaces SET embedding_dim = 9",
        "DELETE FROM embedding_spaces",
        "UPDATE messages SET text = 'changed'",
        "UPDATE citations SET document_id = gen_random_uuid()",
        "UPDATE answer_reports SET reason = 'other'",
        "UPDATE answer_reports SET note = 'x', reviewed_at = now()",
        "UPDATE usage_events SET quantity = 0",
        "DELETE FROM usage_events",
        "INSERT INTO messages (id, workspace_id, conversation_id, role, text, language, source,"
        " stopped, created_at) SELECT gen_random_uuid(), :other, id, 'user', 'x', 'en', 'text',"
        " false, now() FROM conversations",
        "ALTER TABLE memberships DISABLE ROW LEVEL SECURITY",
    ],
)
async def test_postgres_refuses_forbidden_writes(database, two, statement):
    a, b = two
    async with database.session(a) as session:
        parameters = {"other": b.workspace_id} if ":other" in statement else {}
        with pytest.raises(DBAPIError) as caught:
            await session.execute(text(statement), parameters)
        # 42501: insufficient privilege, which also covers policy violations
        assert caught.value.orig.sqlstate == "42501"


@pytest.mark.postgres
async def test_postgres_shows_nothing_without_a_workspace(database, two):
    async with database.session() as session:
        for table in (*(m.__tablename__ for m in TENANT_MODELS), "workspaces"):
            assert await session.scalar(text(f"SELECT count(*) FROM {table}")) == 0, table


@pytest.mark.postgres
async def test_every_tenant_table_is_protected(database):
    tables = {t.name for t in Base.metadata.tables.values() if "workspace_id" in t.columns}
    async with database.session() as session:
        rows = await session.execute(
            text("SELECT relname FROM pg_class WHERE relrowsecurity AND relforcerowsecurity")
        )
        assert tables | {"workspaces"} <= {r[0] for r in rows}
        unsafe = await session.scalar(
            text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
        )
        assert unsafe is False


@pytest.mark.postgres
async def test_deletion_progress_can_be_recorded(database, two):
    async with database.session(two[0]) as session:
        changed = await session.execute(
            update(DeletionLedger).values(
                attempts=DeletionLedger.attempts + 1,
                last_error="storage_unreachable",
                next_retry_at=datetime.now(UTC),
                completed_at=None,
            )
        )
        assert changed.rowcount == 1
        await session.commit()
