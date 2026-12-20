"""Invitations. The link is "<workspace id>.<secret>"; only a hash of it is stored."""

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.mailer import Mailer, bilingual
from app.core.config import Settings
from app.core.errors import fail
from app.db.models import Invitation, Role


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def workspace_of(token: str) -> uuid.UUID:
    try:
        return uuid.UUID(token.partition(".")[0])
    except ValueError:
        raise fail(400, "invitation_invalid") from None


def add_invitation(
    session: AsyncSession, settings: Settings, workspace_id: uuid.UUID, email: str, role: Role
) -> tuple[Invitation, str]:
    token = f"{workspace_id}.{secrets.token_urlsafe(32)}"
    invitation = Invitation(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        email=email.lower(),
        role=role.value,
        token_hash=_hash(token),
        expires_at=datetime.now(UTC) + timedelta(hours=settings.invitation_hours),
    )
    session.add(invitation)
    return invitation, token


async def send_invitation(mailer: Mailer, settings: Settings, email: str, token: str) -> None:
    hours = settings.invitation_hours
    await mailer.send(
        email,
        "You are invited to VoiceRAG / دعوة للانضمام إلى VoiceRAG",
        bilingual(
            f"Use this link within {hours} hours to join:",
            f"استخدم هذا الرابط خلال {hours} ساعة للانضمام:",
            f"{settings.public_url}/en/invitation#{token}",
        ),
    )


async def find_invitation(session: AsyncSession, token: str) -> Invitation:
    invitation = await session.scalar(
        select(Invitation).where(
            Invitation.token_hash == _hash(token),
            Invitation.accepted_at.is_(None),
            Invitation.expires_at > datetime.now(UTC),
        )
    )
    if invitation is None:
        raise fail(400, "invitation_invalid")
    return invitation


async def consume(session: AsyncSession, invitation: Invitation) -> None:
    """Mark as used. Of two simultaneous requests, only one succeeds. Caller commits."""
    used = await session.execute(
        update(Invitation)
        .where(Invitation.id == invitation.id, Invitation.accepted_at.is_(None))
        .values(accepted_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )
    if used.rowcount != 1:
        raise fail(400, "invitation_invalid")
