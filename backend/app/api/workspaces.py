"""Members and invitations of one workspace, and workspace creation by the operator."""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter
from pydantic import BaseModel, EmailStr, Field, StringConstraints
from sqlalchemy import select

from app.api.deps import Access, AdminDep, MemberDep, OperatorDep, ServicesDep, SessionDep
from app.core import limits
from app.core.errors import fail
from app.core.invitations import add_invitation, send_invitation
from app.db.models import AuditLog, Invitation, Membership, Provider, Role, User, Workspace
from app.db.session import Scope, change_scope

router = APIRouter(prefix="/api/workspaces/{workspace_id}", tags=["workspace"])
operator_router = APIRouter(prefix="/api/operator", tags=["operator"])

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class WorkspaceOut(BaseModel):
    id: uuid.UUID
    name: str


class OperatorWorkspaceOut(WorkspaceOut):
    allowed_providers: list[Provider] | None
    strict_local_only: bool
    ocr_pages_per_month: int
    page_limit: int
    member_limit: int


class AllowedIn(BaseModel):
    allowed: list[Provider] | None


class WorkspaceSettingsIn(BaseModel):
    # On: no language, speech, embedding or OCR call leaves for an outside provider.
    strict_local_only: bool | None = None
    ocr_pages_per_month: int | None = Field(default=None, ge=0, le=1_000_000)
    # Lower than what is there now: nothing is removed, but nothing more fits.
    page_limit: int | None = Field(default=None, ge=0, le=1_000_000)
    member_limit: int | None = Field(default=None, ge=1, le=10_000)


class WorkspaceWithRoleOut(WorkspaceOut):
    role: Role


class MemberOut(BaseModel):
    id: uuid.UUID
    email: str
    role: Role
    is_you: bool
    # Questions a day. Empty: the workspace's default.
    daily_question_quota: int | None = None


class InvitationOut(BaseModel):
    id: uuid.UUID
    email: str
    role: Role
    expires_at: datetime


class InviteIn(BaseModel):
    email: EmailStr
    role: Role


class RoleIn(BaseModel):
    role: Role


class NewWorkspaceIn(BaseModel):
    name: Name
    admin_email: EmailStr


@router.get("")
async def read_workspace(access: MemberDep) -> WorkspaceWithRoleOut:
    name = await access.session.scalar(select(Workspace.name))
    return WorkspaceWithRoleOut(id=access.workspace_id, name=name, role=access.role)


@router.get("/members")
async def list_members(access: AdminDep) -> list[MemberOut]:
    rows = await access.session.execute(
        select(
            Membership.id,
            Membership.role,
            Membership.daily_question_quota,
            User.id.label("user_id"),
            User.email,
        )
        .join(User, User.id == Membership.user_id)
        .order_by(User.email)
    )
    return [
        MemberOut(
            id=r.id,
            email=r.email,
            role=r.role,
            is_you=r.user_id == access.user.id,
            daily_question_quota=r.daily_question_quota,
        )
        for r in rows
    ]


async def _change_member(access: Access, membership_id: uuid.UUID, keeps_admin: bool) -> Membership:
    """Lock the admins first, so two requests cannot remove the last one together."""
    admins = (
        await access.session.scalars(
            select(Membership)
            .where(Membership.role == Role.ADMIN.value)
            .order_by(Membership.id)
            .with_for_update()
        )
    ).all()
    membership = await access.session.scalar(
        select(Membership).where(Membership.id == membership_id)
    )
    if membership is None:
        raise fail(404, "not_found")
    if not keeps_admin and [a.id for a in admins] == [membership.id]:
        raise fail(409, "last_admin")
    return membership


@router.patch("/members/{membership_id}", status_code=204)
async def change_role(membership_id: uuid.UUID, body: RoleIn, access: AdminDep) -> None:
    membership = await _change_member(access, membership_id, body.role is Role.ADMIN)
    membership.role = body.role.value
    access.audit(f"member.role.{body.role.value}", membership.user_id)
    await access.session.commit()


@router.delete("/members/{membership_id}", status_code=204)
async def remove_member(membership_id: uuid.UUID, access: AdminDep) -> None:
    membership = await _change_member(access, membership_id, keeps_admin=False)
    access.audit("member.removed", membership.user_id)
    await access.session.delete(membership)
    await access.session.commit()


@router.get("/invitations")
async def list_invitations(access: AdminDep) -> list[InvitationOut]:
    rows = await access.session.scalars(
        select(Invitation)
        .where(Invitation.accepted_at.is_(None), Invitation.expires_at > datetime.now(UTC))
        .order_by(Invitation.email)
    )
    return [
        InvitationOut(id=i.id, email=i.email, role=i.role, expires_at=i.expires_at) for i in rows
    ]


@router.post("/invitations", status_code=201)
async def invite(body: InviteIn, access: AdminDep, services: ServicesDep) -> InvitationOut:
    email = body.email.lower()
    already = await access.session.scalar(
        select(Membership.id).join(User, User.id == Membership.user_id).where(User.email == email)
    )
    if already:
        raise fail(409, "already_member")
    await limits.take_turn(access.session)
    invitation, token = add_invitation(
        access.session, services.settings, access.workspace_id, email, body.role
    )
    await access.session.flush()
    people = await limits.members(access.session)
    people += await limits.open_invitations(access.session, datetime.now(UTC))
    if people > await limits.member_limit(access.session):
        await access.session.rollback()
        raise fail(409, "member_limit_reached")
    access.audit("invitation.created", invitation.id)
    await access.session.commit()
    await send_invitation(services.mailer, services.settings, email, token)
    return InvitationOut(
        id=invitation.id, email=email, role=body.role, expires_at=invitation.expires_at
    )


@router.delete("/invitations/{invitation_id}", status_code=204)
async def cancel_invitation(invitation_id: uuid.UUID, access: AdminDep) -> None:
    invitation = await access.session.scalar(
        select(Invitation).where(Invitation.id == invitation_id, Invitation.accepted_at.is_(None))
    )
    if invitation is None:
        raise fail(404, "not_found")
    access.audit("invitation.cancelled", invitation.id)
    await access.session.delete(invitation)
    await access.session.commit()


@operator_router.get("/workspaces")
async def list_workspaces(_: OperatorDep, session: SessionDep) -> list[OperatorWorkspaceOut]:
    rows = await session.scalars(select(Workspace).order_by(Workspace.name))
    return [
        OperatorWorkspaceOut(
            id=w.id,
            name=w.name,
            allowed_providers=w.allowed_providers,
            strict_local_only=w.strict_local_only,
            ocr_pages_per_month=w.ocr_pages_per_month,
            page_limit=w.page_limit,
            member_limit=w.member_limit,
        )
        for w in rows
    ]


@operator_router.patch("/workspaces/{workspace_id}", status_code=204)
async def change_workspace(
    workspace_id: uuid.UUID, body: WorkspaceSettingsIn, current: OperatorDep, session: SessionDep
) -> None:
    """Privacy and limits. A change applies to the next outside call, also in a job already
    running. Lowering the OCR allowance leaves approved pages approved. Only what really
    changed is written to the audit log."""
    await change_scope(
        session, Scope(workspace_id=workspace_id, user_id=current.user.id, operator=True)
    )
    workspace = await session.scalar(select(Workspace).where(Workspace.id == workspace_id))
    if workspace is None:
        raise fail(404, "not_found")
    changes = []
    if body.strict_local_only not in (None, workspace.strict_local_only):
        workspace.strict_local_only = body.strict_local_only
        changes.append("workspace.strict_local_only_" + ("on" if body.strict_local_only else "off"))
    for name, action in (
        ("ocr_pages_per_month", "workspace.ocr_allowance"),
        ("page_limit", "workspace.page_limit"),
        ("member_limit", "workspace.member_limit"),
    ):
        value = getattr(body, name)
        if value not in (None, getattr(workspace, name)):
            setattr(workspace, name, value)
            changes.append(action)
    for action in changes:
        session.add(
            AuditLog(
                workspace_id=workspace_id,
                actor_id=current.user.id,
                action=action,
                target_id=workspace_id,
            )
        )
    await session.commit()


@operator_router.put("/workspaces/{workspace_id}/providers", status_code=204)
async def set_allowed_providers(
    workspace_id: uuid.UUID, body: AllowedIn, current: OperatorDep, session: SessionDep
) -> None:
    """Which providers a workspace may send its data to. Saved keys are kept but not used."""
    await change_scope(
        session, Scope(workspace_id=workspace_id, user_id=current.user.id, operator=True)
    )
    workspace = await session.scalar(select(Workspace).where(Workspace.id == workspace_id))
    if workspace is None:
        raise fail(404, "not_found")
    workspace.allowed_providers = (
        None if body.allowed is None else sorted({p.value for p in body.allowed})
    )
    session.add(
        AuditLog(
            workspace_id=workspace_id,
            actor_id=current.user.id,
            action="workspace.providers",
            target_id=workspace_id,
        )
    )
    await session.commit()


@operator_router.post("/workspaces", status_code=201)
async def create_workspace(
    body: NewWorkspaceIn, current: OperatorDep, session: SessionDep, services: ServicesDep
) -> WorkspaceOut:
    """Create a workspace and invite its first admin. The operator does not become a member."""
    workspace_id = uuid.uuid4()
    await change_scope(
        session, Scope(workspace_id=workspace_id, user_id=current.user.id, operator=True)
    )
    session.add(Workspace(id=workspace_id, name=body.name))
    await session.flush()
    email = body.admin_email.lower()
    invitation, token = add_invitation(session, services.settings, workspace_id, email, Role.ADMIN)
    for action, target in (
        ("workspace.created", workspace_id),
        ("invitation.created", invitation.id),
    ):
        session.add(
            AuditLog(
                workspace_id=workspace_id,
                actor_id=current.user.id,
                action=action,
                target_id=target,
            )
        )
    await session.commit()
    await send_invitation(services.mailer, services.settings, email, token)
    return WorkspaceOut(id=workspace_id, name=body.name)
