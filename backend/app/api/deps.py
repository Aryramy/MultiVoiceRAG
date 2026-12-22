"""Who is asking, and what they may reach. Every permission check is here."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.embeddings import Embedder
from app.adapters.files import FileStore
from app.adapters.mailer import Mailer
from app.adapters.vector_store import VectorStore
from app.core.config import Settings
from app.core.crypto import SecretBox
from app.core.errors import fail
from app.core.safe_http import SafeClient
from app.core.throttle import Throttle
from app.core.users import SessionStrategy, UserManager
from app.db.models import AccessToken, AuditLog, Membership, Role, User
from app.db.session import Database, Scope, change_scope
from app.rag.pipeline import Pipeline
from app.voice.sessions import VoiceSessions
from app.voice.speech import Voices

COOKIE = "vr_session"


@dataclass
class Services:
    settings: Settings
    database: Database
    mailer: Mailer
    box: SecretBox
    http: SafeClient
    files: FileStore
    vectors: VectorStore
    # Shared with the worker, so a real model is in memory once.
    embedder: Embedder
    pipeline: Pipeline
    voices: Voices
    voice_sessions: VoiceSessions
    # One untrusted file open at a time, for uploads and the worker together, to save memory.
    check_slot: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(1))


def get_services(request: Request) -> Services:
    return request.app.state.services


ServicesDep = Annotated[Services, Depends(get_services)]


async def get_session(services: ServicesDep) -> AsyncIterator[AsyncSession]:
    async with services.database.session() as session:
        yield session


SessionDep = Annotated[AsyncSession, Depends(get_session)]


def get_manager(services: ServicesDep, session: SessionDep) -> UserManager:
    return UserManager(session, services.settings, services.mailer)


ManagerDep = Annotated[UserManager, Depends(get_manager)]


def get_strategy(services: ServicesDep, session: SessionDep) -> SessionStrategy:
    return SessionStrategy(session, services.settings)


StrategyDep = Annotated[SessionStrategy, Depends(get_strategy)]


def get_throttle(services: ServicesDep, session: SessionDep) -> Throttle:
    return Throttle(session, services.settings)


ThrottleDep = Annotated[Throttle, Depends(get_throttle)]


@dataclass
class SignedIn:
    user: User
    token: AccessToken
    raw_token: str
    needs_two_step: bool

    @property
    def next_step(self) -> str | None:
        """What is still missing before this session can be used."""
        if self.user.totp_enabled:
            return None if self.token.mfa_verified else "verify"
        return "setup" if self.needs_two_step else None


async def optional_sign_in(
    request: Request, session: SessionDep, manager: ManagerDep, strategy: StrategyDep
) -> SignedIn | None:
    raw = request.cookies.get(COOKIE)
    user = await strategy.read_token(raw, manager)
    if raw is None or user is None or not user.is_active:
        return None
    token = await strategy.database.get_by_token(raw)
    if token is None:
        return None
    await change_scope(session, Scope(user_id=user.id))
    admin_of = await session.scalar(
        select(func.count()).select_from(Membership).where(Membership.role == Role.ADMIN.value)
    )
    return SignedIn(user, token, raw, needs_two_step=user.is_superuser or bool(admin_of))


async def started_sign_in(
    current: Annotated[SignedIn | None, Depends(optional_sign_in)],
) -> SignedIn:
    """Password accepted; two-step sign-in may still be missing. Use only for sign-in routes."""
    if current is None:
        raise fail(401, "not_signed_in")
    return current


async def signed_in(current: Annotated[SignedIn, Depends(started_sign_in)]) -> SignedIn:
    if current.next_step:
        raise fail(403, f"two_step_{current.next_step}")
    return current


OptionalSignInDep = Annotated[SignedIn | None, Depends(optional_sign_in)]
StartedSignInDep = Annotated[SignedIn, Depends(started_sign_in)]
SignedInDep = Annotated[SignedIn, Depends(signed_in)]


@dataclass
class Access:
    """A verified member. `session` can only see this workspace."""

    session: AsyncSession
    workspace_id: uuid.UUID
    user: User
    role: Role

    def __post_init__(self) -> None:
        # A rollback expires `user`, and reading it again would need a query.
        self.user_id = self.user.id

    def audit(self, action: str, target_id: uuid.UUID | None = None) -> None:
        self.session.add(
            AuditLog(
                workspace_id=self.workspace_id,
                actor_id=self.user_id,
                action=action,
                target_id=target_id,
            )
        )


async def member(workspace_id: uuid.UUID, current: SignedInDep, session: SessionDep) -> Access:
    role = await session.scalar(
        select(Membership.role).where(
            Membership.workspace_id == workspace_id, Membership.user_id == current.user.id
        )
    )
    if role is None:
        raise fail(404, "not_found")
    await change_scope(session, Scope(workspace_id=workspace_id, user_id=current.user.id))
    return Access(session, workspace_id, current.user, Role(role))


async def admin(access: Annotated[Access, Depends(member)]) -> Access:
    if access.role is not Role.ADMIN:
        raise fail(403, "not_allowed")
    return access


async def operator(current: SignedInDep, session: SessionDep) -> SignedIn:
    if not current.user.is_superuser:
        raise fail(404, "not_found")
    await change_scope(session, Scope(user_id=current.user.id, operator=True))
    return current


MemberDep = Annotated[Access, Depends(member)]
AdminDep = Annotated[Access, Depends(admin)]
OperatorDep = Annotated[SignedIn, Depends(operator)]


def client_address(request: Request) -> str:
    return request.client.host if request.client else "unknown"
