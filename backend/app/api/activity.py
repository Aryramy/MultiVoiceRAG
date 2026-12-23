"""What happened in a workspace, for its admins: basic usage and the audit log. Read only.

Usage holds counts, never questions or answers. Audit entries hold ids; names are looked up when
the log is read, so an entry about something since deleted shows no name.
"""

import uuid
from datetime import UTC, datetime, timedelta
from datetime import time as day_start
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import and_, case, func, or_, select

from app.api.deps import Access, AdminDep
from app.core import limits
from app.core.errors import fail
from app.db.models import (
    AuditLog,
    ChatSettings,
    Document,
    DocumentVersion,
    Invitation,
    Membership,
    UsageEvent,
    User,
    Workspace,
)
from app.ingestion.ocr_plan import month_usage, this_month
from app.rag.pipeline import DEFAULT_DAILY_QUOTA

router = APIRouter(prefix="/api/workspaces/{workspace_id}", tags=["activity"])

USAGE_DAYS = 30
PAGE_SIZE = 50


# Usage


class MemberUsage(BaseModel):
    email: str
    today: int
    period: int
    daily_quota: int


class ProviderUsage(BaseModel):
    # A name from Provider, or the laptop's simulated writer.
    provider: str
    answers: int


class UsageOut(BaseModel):
    days: int
    questions_today: int
    questions_period: int
    # Questions of people who are no longer members, already in the total.
    former_members_period: int
    # Answers a model was asked to write. The rest were refused or needed none.
    providers: list[ProviderUsage]
    members: list[MemberUsage]
    pages: int
    page_limit: int
    people: int
    invited: int
    member_limit: int
    ocr_used: int
    ocr_reserved: int
    ocr_limit: int


@router.get("/usage")
async def read_usage(access: AdminDep) -> UsageOut:
    session, now = access.session, datetime.now(UTC)
    # The same day as the quota: it starts at midnight UTC.
    today = datetime.combine(now.date(), day_start(), tzinfo=UTC)
    since = today - timedelta(days=USAGE_DAYS - 1)
    asked = {
        row.user_id: (int(row.today), row.period)
        for row in await session.execute(
            select(
                UsageEvent.user_id,
                func.sum(case((UsageEvent.created_at >= today, 1), else_=0)).label("today"),
                func.count().label("period"),
            )
            .where(UsageEvent.kind == "question", UsageEvent.created_at >= since)
            .group_by(UsageEvent.user_id)
        )
    }
    answers = await session.execute(
        select(UsageEvent.provider, func.count().label("answers"))
        .where(
            UsageEvent.kind == "answer",
            UsageEvent.provider.is_not(None),
            UsageEvent.created_at >= since,
        )
        .group_by(UsageEvent.provider)
        .order_by(UsageEvent.provider)
    )
    default = await session.scalar(select(ChatSettings.daily_question_quota))
    people = (
        await session.execute(
            select(User.id, User.email, Membership.daily_question_quota)
            .join(Membership, Membership.user_id == User.id)
            .order_by(User.email)
        )
    ).all()
    members = []
    for person in people:
        count_today, count_period = asked.pop(person.id, (0, 0))
        quota = person.daily_question_quota
        if quota is None:
            quota = DEFAULT_DAILY_QUOTA if default is None else default
        members.append(
            MemberUsage(
                email=person.email, today=count_today, period=count_period, daily_quota=quota
            )
        )
    # What is left in `asked` belongs to people who have been removed.
    former_today = sum(today_count for today_count, _ in asked.values())
    former = sum(period for _, period in asked.values())
    workspace = await session.scalar(select(Workspace))
    reserved, used = await month_usage(session, this_month())
    return UsageOut(
        days=USAGE_DAYS,
        questions_today=sum(m.today for m in members) + former_today,
        questions_period=sum(m.period for m in members) + former,
        former_members_period=former,
        providers=[ProviderUsage(provider=r.provider, answers=r.answers) for r in answers],
        members=members,
        pages=await limits.pages_held(session),
        page_limit=workspace.page_limit,
        people=len(members),
        invited=await limits.open_invitations(session, now),
        member_limit=workspace.member_limit,
        ocr_used=used,
        ocr_reserved=reserved,
        ocr_limit=workspace.ocr_pages_per_month,
    )


# Audit log


class AuditOut(BaseModel):
    id: uuid.UUID
    created_at: datetime
    action: str
    actor: Literal["member", "former_member", "operator", "system"]
    # Empty for the platform operator, who is not one of the workspace's people.
    actor_email: str | None
    # The person or document it was about, while it still exists.
    target: str | None


class AuditPage(BaseModel):
    entries: list[AuditOut]
    # Pass as `before` for the next page. Empty on the last one.
    next: uuid.UUID | None


@router.get("/audit")
async def read_audit(access: AdminDep, before: uuid.UUID | None = None) -> AuditPage:
    """Newest first. New entries do not shift the pages."""
    query = select(AuditLog).order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
    if before is not None:
        last = await access.session.scalar(select(AuditLog).where(AuditLog.id == before))
        if last is None:
            raise fail(404, "not_found")
        query = query.where(
            or_(
                AuditLog.created_at < last.created_at,
                and_(AuditLog.created_at == last.created_at, AuditLog.id < last.id),
            )
        )
    found = (await access.session.scalars(query.limit(PAGE_SIZE + 1))).all()
    entries = found[:PAGE_SIZE]
    people = await _people(access, entries)
    targets = await _targets(access, entries)
    return AuditPage(
        entries=[
            AuditOut(
                id=entry.id,
                created_at=entry.created_at,
                action=entry.action,
                actor=people.get(entry.actor_id, ("system", None))[0],
                actor_email=people.get(entry.actor_id, ("system", None))[1],
                target=targets.get(entry.target_id),
            )
            for entry in entries
        ],
        next=entries[-1].id if len(found) > PAGE_SIZE else None,
    )


async def _people(access: Access, entries) -> dict[uuid.UUID, tuple[str, str | None]]:
    ids = {e.actor_id for e in entries if e.actor_id}
    if not ids:
        return {}
    members = set(
        await access.session.scalars(select(Membership.user_id).where(Membership.user_id.in_(ids)))
    )
    result: dict[uuid.UUID, tuple[str, str | None]] = {}
    for user in await access.session.scalars(select(User).where(User.id.in_(ids))):
        if user.id in members:
            result[user.id] = ("member", user.email)
        elif user.is_superuser:
            result[user.id] = ("operator", None)
        else:
            result[user.id] = ("former_member", user.email)
    return result


async def _targets(access: Access, entries) -> dict[uuid.UUID, str]:
    def ids(prefix: str) -> set[uuid.UUID]:
        return {e.target_id for e in entries if e.target_id and e.action.startswith(prefix)}

    session = access.session
    result: dict[uuid.UUID, str] = {}
    if people := ids("member"):
        # Older quota entries name the membership, the rest name the person.
        rows = await session.execute(
            select(Membership.id, User.email)
            .join(User, User.id == Membership.user_id)
            .where(Membership.id.in_(people))
        )
        result.update(rows.tuples().all())
        rows = await session.execute(select(User.id, User.email).where(User.id.in_(people)))
        result.update(rows.tuples().all())
    if invitations := ids("invitation."):
        rows = await session.execute(
            select(Invitation.id, Invitation.email).where(Invitation.id.in_(invitations))
        )
        result.update(rows.tuples().all())
    if documents := ids("document."):
        rows = await session.execute(
            select(Document.id, Document.title).where(Document.id.in_(documents))
        )
        result.update(rows.tuples().all())
        rows = await session.execute(
            select(DocumentVersion.id, Document.title)
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(DocumentVersion.id.in_(documents))
        )
        result.update(rows.tuples().all())
    return result
