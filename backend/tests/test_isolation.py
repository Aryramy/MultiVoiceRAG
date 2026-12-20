"""One workspace must never reach another. A failure here blocks release."""

import uuid

import pytest
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import DBAPIError

from app.db.models import (
    AuditLog,
    Base,
    Invitation,
    Membership,
    Provider,
    ProviderKey,
    Role,
    TenantMixin,
    User,
    Workspace,
)
from app.db.session import Scope, ScopeError

TENANT_MODELS = TenantMixin.__subclasses__()


@pytest.fixture
async def two(database):
    """Workspaces A and B, each with one member, invitation and audit entry."""
    from datetime import UTC, datetime, timedelta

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
                        expires_at=datetime.now(UTC) + timedelta(hours=1),
                    ),
                    AuditLog(action="test"),
                    ProviderKey(
                        provider=Provider.OPENAI.value, secret="v1:x", key_version=1, hint=""
                    ),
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


# Layer 2: PostgreSQL alone. Raw SQL skips every filter in the app.


@pytest.mark.postgres
async def test_postgres_blocks_access_without_app_filters(database, two):
    a, b = two
    other = {"other": b.workspace_id}
    async with database.session(a) as session:
        for table in ("memberships", "invitations", "audit_logs", "provider_keys"):
            rows = await session.execute(text(f"SELECT workspace_id FROM {table}"))
            assert {r[0] for r in rows} == {a.workspace_id}, table
        assert (await session.execute(text("SELECT id FROM workspaces"))).all() == [
            (a.workspace_id,)
        ]
        for statement in (
            "UPDATE memberships SET role = 'client' WHERE workspace_id = :other",
            "DELETE FROM memberships WHERE workspace_id = :other",
            "DELETE FROM invitations WHERE workspace_id = :other",
            "UPDATE provider_keys SET endpoint = 'x' WHERE workspace_id = :other",
            "DELETE FROM provider_keys WHERE workspace_id = :other",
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
        for table in ("memberships", "invitations", "audit_logs", "provider_keys", "workspaces"):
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
