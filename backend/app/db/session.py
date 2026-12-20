"""Database sessions that can only see one workspace.

Layer 1 (SQLite and PostgreSQL): every ORM statement is filtered by the session's scope.
Layer 2 (PostgreSQL only): the same scope is given to row-level security policies.

Use ORM statements only. Raw SQL skips layer 1.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import event, false, select, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session, with_loader_criteria

from app.db.models import Membership, TenantMixin, Workspace


class ScopeError(RuntimeError):
    """Code tried to reach workspace data without, or outside, its workspace."""


@dataclass(frozen=True)
class Scope:
    """Nothing set: no workspace data. user_id only: that user's own memberships."""

    workspace_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    operator: bool = False


class TenantSession(Session):
    @property
    def scope(self) -> Scope:
        return self.info.get("scope", Scope())


SET_SCOPE = text(
    "SELECT set_config('app.workspace_id', :workspace, true),"
    " set_config('app.user_id', :user, true),"
    " set_config('app.operator', :operator, true)"
)


def _scope_params(scope: Scope) -> dict[str, str]:
    return {
        "workspace": str(scope.workspace_id or ""),
        "user": str(scope.user_id or ""),
        "operator": "on" if scope.operator else "",
    }


@event.listens_for(TenantSession, "after_begin")
def _give_scope_to_postgres(session: TenantSession, _transaction, connection) -> None:
    if connection.dialect.name == "postgresql":
        connection.execute(SET_SCOPE, _scope_params(session.scope))


@event.listens_for(TenantSession, "do_orm_execute")
def _filter_by_scope(state) -> None:
    if state.is_column_load or state.is_relationship_load:
        return
    scope: Scope = state.session.scope
    workspace_id, user_id = scope.workspace_id, scope.user_id
    tenant_models = {m.class_ for m in state.all_mappers if issubclass(m.class_, TenantMixin)}

    if state.is_insert and tenant_models:
        raise ScopeError("Add workspace rows as objects, not with insert statements")

    if workspace_id is not None:
        options = [
            with_loader_criteria(
                TenantMixin, lambda cls: cls.workspace_id == workspace_id, include_aliases=True
            )
        ]
        if not scope.operator:
            options.append(
                with_loader_criteria(Workspace, Workspace.id == workspace_id, include_aliases=True)
            )
    else:
        allowed = {Membership} if user_id is not None else set()
        if tenant_models - allowed:
            raise ScopeError("Workspace data was queried without a workspace")
        own = Membership.user_id == user_id if user_id is not None else false()
        options = [
            with_loader_criteria(
                model, own if model is Membership else false(), include_aliases=True
            )
            for model in TenantMixin.__subclasses__()
        ]
        if not scope.operator:
            table = Membership.__table__
            mine = select(table.c.workspace_id).where(table.c.user_id == user_id)
            options.append(
                with_loader_criteria(
                    Workspace,
                    Workspace.id.in_(mine) if user_id is not None else false(),
                    include_aliases=True,
                )
            )
    state.statement = state.statement.options(*options)


@event.listens_for(TenantSession, "before_flush")
def _check_writes(session: TenantSession, _context, _instances) -> None:
    scope = session.scope
    changed = [
        *session.new,
        *(o for o in session.dirty if session.is_modified(o)),
        *session.deleted,
    ]
    for item in changed:
        if isinstance(item, Workspace) and not scope.operator:
            raise ScopeError("Only an operator may change workspaces")
        if isinstance(item, TenantMixin):
            if scope.workspace_id is None:
                raise ScopeError("Workspace data was changed without a workspace")
            if item.workspace_id is None:
                item.workspace_id = scope.workspace_id
            if item.workspace_id != scope.workspace_id:
                raise ScopeError("Workspace data was changed from another workspace")


class Database:
    def __init__(self, url: str) -> None:
        self.engine: AsyncEngine = create_async_engine(url, pool_pre_ping=True)
        if self.engine.dialect.name == "sqlite":
            event.listen(self.engine.sync_engine, "connect", _prepare_sqlite)
        self._factory = async_sessionmaker(
            self.engine, sync_session_class=TenantSession, expire_on_commit=False
        )

    def session(self, scope: Scope | None = None) -> AsyncSession:
        return self._factory(info={"scope": scope or Scope()})

    async def close(self) -> None:
        await self.engine.dispose()


async def change_scope(session: AsyncSession, scope: Scope) -> None:
    """Move a session to another scope, including any transaction already open."""
    session.info["scope"] = scope
    if session.in_transaction() and session.get_bind().dialect.name == "postgresql":
        await session.execute(SET_SCOPE, _scope_params(scope))


def _prepare_sqlite(connection, _record) -> None:
    cursor = connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.close()
