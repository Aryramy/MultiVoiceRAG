"""What a workspace may hold: pages and people. The operator sets both on the workspace.

A lower limit stops new additions and removes nothing. Take the turn first, make the change,
then count with that change included, all in one transaction: two additions at the same moment
then cannot both take the last place.
"""

import uuid

from sqlalchemy import distinct, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Document,
    DocumentVersion,
    Invitation,
    Membership,
    VersionState,
    Workspace,
)
from app.db.session import TenantSession

# Versions that take up pages. Rejected, expired and failed ones cannot be searched.
HELD = (
    VersionState.QUEUED.value,
    VersionState.PROCESSING.value,
    VersionState.AWAITING_OCR.value,
    VersionState.SEARCHABLE.value,
)


async def take_turn(session: AsyncSession) -> None:
    """One addition at a time in this workspace, until the transaction ends. SQLite has one
    writer anyway, once the transaction has written something."""
    if session.get_bind().dialect.name != "postgresql":
        return
    sync: TenantSession = session.sync_session
    key = int.from_bytes(sync.scope.workspace_id.bytes[:8], "big", signed=True)
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


async def pages_held(session: AsyncSession, except_document: uuid.UUID | None = None) -> int:
    """Pages of every document but one: a replacement takes the place of its old version."""
    # Imported here: deletion imports the file and vector adapters.
    from app.ingestion.deletion import ledgered

    query = (
        select(func.sum(DocumentVersion.page_count))
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(
            Document.deleted_at.is_(None),
            DocumentVersion.state.in_(HELD),
            ~ledgered(DocumentVersion.id),
        )
    )
    if except_document is not None:
        query = query.where(DocumentVersion.document_id != except_document)
    return int(await session.scalar(query) or 0)


async def page_room(session: AsyncSession, document_id: uuid.UUID | None = None) -> int:
    """Pages this document may have. Zero or less: nothing more fits."""
    limit = await session.scalar(select(Workspace.page_limit))
    return limit - await pages_held(session, document_id)


async def members(session: AsyncSession) -> int:
    return await session.scalar(select(func.count()).select_from(Membership))


async def open_invitations(session: AsyncSession, now) -> int:
    """People, not invitations: the same address may be invited twice."""
    return await session.scalar(
        select(func.count(distinct(Invitation.email))).where(
            Invitation.accepted_at.is_(None), Invitation.expires_at > now
        )
    )


async def member_limit(session: AsyncSession) -> int:
    return await session.scalar(select(Workspace.member_limit))
