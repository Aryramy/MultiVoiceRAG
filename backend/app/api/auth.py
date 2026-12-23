"""Sign-in, two-step sign-in, password reset and accepting invitations."""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Request, Response
from fastapi_users.exceptions import (
    InvalidPasswordException,
    InvalidResetPasswordToken,
    UserAlreadyExists,
    UserInactive,
    UserNotExists,
)
from pydantic import BaseModel, EmailStr, StringConstraints
from sqlalchemy import select

from app.api.deps import (
    COOKIE,
    ManagerDep,
    OptionalSignInDep,
    Services,
    ServicesDep,
    SessionDep,
    StartedSignInDep,
    StrategyDep,
    ThrottleDep,
    client_address,
)
from app.core import limits, two_step
from app.core.errors import fail
from app.core.invitations import consume, find_invitation, workspace_of
from app.core.users import NewUser, PasswordSignIn, UserManager
from app.db.models import AuditLog, Membership, Workspace
from app.db.session import Scope, change_scope

router = APIRouter(prefix="/api/auth", tags=["auth"])

Password = Annotated[str, StringConstraints(min_length=1, max_length=128)]
Token = Annotated[str, StringConstraints(min_length=1, max_length=1000)]
Code = Annotated[str, StringConstraints(min_length=6, max_length=40)]


class LoginIn(BaseModel):
    email: EmailStr
    password: Password


class EmailIn(BaseModel):
    email: EmailStr


class ResetIn(BaseModel):
    token: Token
    password: Password


class CodeIn(BaseModel):
    code: Code


class InvitationTokenIn(BaseModel):
    token: Token


class AcceptIn(BaseModel):
    token: Token
    password: Password | None = None


class WorkspaceOut(BaseModel):
    id: str
    name: str
    role: str


class MeOut(BaseModel):
    email: str
    operator: bool
    two_step_enabled: bool
    next_step: str | None
    workspaces: list[WorkspaceOut]


class SetupOut(BaseModel):
    secret: str
    uri: str


class RecoveryCodesOut(BaseModel):
    recovery_codes: list[str]


class InvitationOut(BaseModel):
    email: str
    role: str
    workspace: str


def set_cookie(response: Response, services: Services, token: str) -> None:
    response.set_cookie(
        COOKIE,
        token,
        max_age=services.settings.session_hours * 3600,
        httponly=True,
        secure=services.settings.hosted,
        samesite="lax",
    )


@router.post("/login", status_code=204)
async def login(
    body: LoginIn,
    request: Request,
    response: Response,
    services: ServicesDep,
    manager: ManagerDep,
    strategy: StrategyDep,
    throttle: ThrottleDep,
) -> None:
    await throttle.check("login", body.email, client_address(request))
    user = await PasswordSignIn(manager).authenticate(body.model_dump())
    if user is None:
        raise fail(401, "wrong_email_or_password")
    await throttle.clear("login", body.email)
    set_cookie(response, services, await strategy.write_token(user))


@router.post("/logout", status_code=204)
async def logout(current: StartedSignInDep, strategy: StrategyDep, response: Response) -> None:
    await strategy.destroy_token(current.raw_token, current.user)
    response.delete_cookie(COOKIE)


@router.get("/me")
async def me(current: StartedSignInDep, session: SessionDep) -> MeOut:
    workspaces = []
    if current.next_step is None:
        rows = await session.execute(
            select(Workspace.id, Workspace.name, Membership.role)
            .join(Membership, Membership.workspace_id == Workspace.id)
            .order_by(Workspace.name)
        )
        workspaces = [WorkspaceOut(id=str(r.id), name=r.name, role=r.role) for r in rows]
    return MeOut(
        email=current.user.email,
        operator=current.user.is_superuser,
        two_step_enabled=current.user.totp_enabled,
        next_step=current.next_step,
        workspaces=workspaces,
    )


@router.post("/two-step/setup")
async def setup_two_step(
    current: StartedSignInDep, session: SessionDep, services: ServicesDep
) -> SetupOut:
    if current.user.totp_enabled:
        raise fail(409, "two_step_already_on")
    secret, uri = await two_step.start_setup(session, services.box, current.user)
    return SetupOut(secret=secret, uri=uri)


@router.post("/two-step/enable")
async def enable_two_step(
    body: CodeIn,
    request: Request,
    response: Response,
    current: StartedSignInDep,
    session: SessionDep,
    services: ServicesDep,
    strategy: StrategyDep,
    throttle: ThrottleDep,
) -> RecoveryCodesOut:
    user = current.user
    if user.totp_enabled:
        raise fail(409, "two_step_already_on")
    await throttle.check("two-step", str(user.id), client_address(request))
    if not await two_step.check_code(session, services.box, user, body.code):
        raise fail(400, "wrong_code")
    user.totp_enabled = True
    codes = await two_step.new_recovery_codes(session, user)
    await session.commit()
    await _replace_session(current, response, services, strategy, throttle)
    return RecoveryCodesOut(recovery_codes=codes)


@router.post("/two-step/verify", status_code=204)
async def verify_two_step(
    body: CodeIn,
    request: Request,
    response: Response,
    current: StartedSignInDep,
    session: SessionDep,
    services: ServicesDep,
    strategy: StrategyDep,
    throttle: ThrottleDep,
) -> None:
    user = current.user
    if not user.totp_enabled:
        raise fail(409, "two_step_setup")
    await throttle.check("two-step", str(user.id), client_address(request))
    accepted = await two_step.check_code(
        session, services.box, user, body.code
    ) or await two_step.use_recovery_code(session, user, body.code)
    if not accepted:
        raise fail(400, "wrong_code")
    await session.commit()
    await _replace_session(current, response, services, strategy, throttle)


async def _replace_session(current, response, services, strategy, throttle) -> None:
    """A new session token after the second step, so the earlier one is worthless."""
    await strategy.destroy_token(current.raw_token, current.user)
    set_cookie(response, services, await strategy.write_token(current.user, mfa_verified=True))
    await throttle.clear("two-step", str(current.user.id))


@router.post("/forgot-password", status_code=202)
async def forgot_password(
    body: EmailIn,
    request: Request,
    background: BackgroundTasks,
    services: ServicesDep,
    throttle: ThrottleDep,
) -> None:
    """Same answer and timing whether or not the account exists."""
    await throttle.check("forgot", body.email, client_address(request))

    async def send() -> None:
        async with services.database.session() as session:
            manager = UserManager(session, services.settings, services.mailer)
            try:
                await manager.forgot_password(await manager.get_by_email(body.email))
            except (UserNotExists, UserInactive):
                return

    background.add_task(send)


@router.post("/reset-password", status_code=204)
async def reset_password(body: ResetIn, manager: ManagerDep) -> None:
    try:
        await manager.reset_password(body.token, body.password)
    except (InvalidResetPasswordToken, UserNotExists, UserInactive):
        raise fail(400, "reset_link_invalid") from None
    except InvalidPasswordException as error:
        raise fail(400, error.reason) from None


@router.post("/invitation")
async def read_invitation(body: InvitationTokenIn, session: SessionDep) -> InvitationOut:
    workspace_id = workspace_of(body.token)
    await change_scope(session, Scope(workspace_id=workspace_id))
    invitation = await find_invitation(session, body.token)
    name = await session.scalar(select(Workspace.name).where(Workspace.id == workspace_id))
    return InvitationOut(email=invitation.email, role=invitation.role, workspace=name)


@router.post("/invitation/accept", status_code=204)
async def accept_invitation(
    body: AcceptIn,
    response: Response,
    current: OptionalSignInDep,
    session: SessionDep,
    services: ServicesDep,
    manager: ManagerDep,
    strategy: StrategyDep,
) -> None:
    workspace_id = workspace_of(body.token)
    await change_scope(session, Scope(workspace_id=workspace_id))
    invitation = await find_invitation(session, body.token)

    # Before an account is made for someone who then could not join.
    if await limits.members(session) >= await limits.member_limit(session):
        joined = current and await session.scalar(
            select(Membership.id).where(Membership.user_id == current.user.id)
        )
        if not joined:
            raise fail(409, "member_limit_reached")

    new_account = False
    if current and current.next_step is None and current.user.email.lower() == invitation.email:
        user = current.user
    else:
        try:
            await manager.get_by_email(invitation.email)
            raise fail(409, "sign_in_first")
        except UserNotExists:
            pass
        if body.password is None:
            raise fail(400, "password_required")
        try:
            user = await manager.create(
                NewUser(email=invitation.email, password=body.password, is_verified=True)
            )
        except InvalidPasswordException as error:
            raise fail(400, error.reason) from None
        except UserAlreadyExists:
            raise fail(409, "sign_in_first") from None
        new_account = True

    await limits.take_turn(session)
    await consume(session, invitation)
    existing = await session.scalar(select(Membership).where(Membership.user_id == user.id))
    if existing is None:
        session.add(Membership(workspace_id=workspace_id, user_id=user.id, role=invitation.role))
        await session.flush()
        if await limits.members(session) > await limits.member_limit(session):
            # Someone took the last place a moment ago. The invitation stays open, and an
            # account just made can sign in and use it when there is room.
            await session.rollback()
            raise fail(409, "member_limit_reached")
    session.add(
        AuditLog(
            workspace_id=workspace_id,
            actor_id=user.id,
            action="invitation.accepted",
            target_id=invitation.id,
        )
    )
    await session.commit()
    if new_account:
        set_cookie(response, services, await strategy.write_token(user))
