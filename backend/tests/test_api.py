"""Sign-in, invitations, roles and workspace access through the API."""

import uuid

import pytest
from sqlalchemy import select, text

from app.db.models import AccessToken, User

from .conftest import PASSWORD


@pytest.fixture
async def operator(world):
    return await world.operator()


async def test_invited_people_get_the_right_role(world, operator):
    workspace, boss = await world.workspace(operator, "عيادة النور")
    client = await world.join(boss, workspace, "client")

    me = (await client.http.get("/api/auth/me")).json()
    assert me["next_step"] is None
    assert me["workspaces"] == [{"id": workspace, "name": "عيادة النور", "role": "client"}]
    members = (await boss.http.get(f"/api/workspaces/{workspace}/members")).json()
    assert {m["email"]: m["role"] for m in members} == {
        boss.email: "admin",
        client.email: "client",
    }


@pytest.mark.parametrize("role", ["staff", "client"])
async def test_only_admins_manage_members(world, operator, role):
    workspace, boss = await world.workspace(operator)
    person = await world.join(boss, workspace, role)
    base = f"/api/workspaces/{workspace}"
    assert (await person.http.get(base)).json()["role"] == role
    some_id = uuid.uuid4()
    for method, path, body in (
        ("GET", "/members", None),
        ("GET", "/invitations", None),
        ("POST", "/invitations", {"email": "a@example.com", "role": "admin"}),
        ("PATCH", f"/members/{some_id}", {"role": "admin"}),
        ("DELETE", f"/members/{some_id}", None),
        ("DELETE", f"/invitations/{some_id}", None),
    ):
        answer = await person.http.request(method, base + path, json=body)
        assert (answer.status_code, answer.json()["detail"]) == (403, "not_allowed"), path


async def test_another_workspace_looks_like_it_does_not_exist(world, operator):
    mine, boss = await world.workspace(operator, "Mine")
    theirs, other = await world.workspace(operator, "Theirs")
    other_member = (await other.http.get(f"/api/workspaces/{theirs}/members")).json()[0]["id"]
    for method, path, body in (
        ("GET", "", None),
        ("GET", "/members", None),
        ("POST", "/invitations", {"email": "a@example.com", "role": "admin"}),
        ("PATCH", f"/members/{other_member}", {"role": "client"}),
        ("DELETE", f"/members/{other_member}", None),
    ):
        answer = await boss.http.request(method, f"/api/workspaces/{theirs}{path}", json=body)
        assert answer.status_code == 404, path
    # Their record through my own workspace
    answer = await boss.http.delete(f"/api/workspaces/{mine}/members/{other_member}")
    assert answer.status_code == 404
    # The operator is not a member either
    assert (await operator.http.get(f"/api/workspaces/{mine}")).status_code == 404


async def test_only_the_operator_creates_workspaces(world, operator):
    _, boss = await world.workspace(operator)
    body = {"name": "X", "admin_email": "a@example.com"}
    assert (await boss.http.post("/api/operator/workspaces", json=body)).status_code == 404
    assert (await boss.http.get("/api/operator/workspaces")).status_code == 404


async def test_removal_and_role_changes_apply_at_once(world, operator):
    workspace, boss = await world.workspace(operator)
    person = await world.join(boss, workspace, "staff")
    base = f"/api/workspaces/{workspace}"
    members = (await boss.http.get(f"{base}/members")).json()
    member_id = next(m["id"] for m in members if m["email"] == person.email)

    assert (
        await boss.http.patch(f"{base}/members/{member_id}", json={"role": "admin"})
    ).status_code == 204
    answer = await person.http.get(base)
    assert (answer.status_code, answer.json()["detail"]) == (403, "two_step_setup")

    assert (await boss.http.delete(f"{base}/members/{member_id}")).status_code == 204
    assert (await person.http.get(base)).status_code == 404


async def test_the_last_admin_cannot_leave(world, operator):
    workspace, boss = await world.workspace(operator)
    base = f"/api/workspaces/{workspace}/members"
    me = (await boss.http.get(base)).json()[0]["id"]
    assert (await boss.http.delete(f"{base}/{me}")).json()["detail"] == "last_admin"
    answer = await boss.http.patch(f"{base}/{me}", json={"role": "staff"})
    assert answer.json()["detail"] == "last_admin"


async def test_admins_must_use_two_step_sign_in(world, operator):
    workspace, boss = await world.workspace(operator)
    fresh = world.person()
    fresh.email = boss.email
    assert (await fresh.login()).status_code == 204
    answer = await fresh.http.get(f"/api/workspaces/{workspace}/members")
    assert (answer.status_code, answer.json()["detail"]) == (403, "two_step_verify")
    assert (await fresh.http.get("/api/auth/me")).json()["workspaces"] == []
    # It cannot be switched off or set up again from a half-finished sign-in
    assert (await fresh.http.post("/api/auth/two-step/setup")).status_code == 409

    old_cookie = fresh.http.cookies["vr_session"]
    code = {"code": boss.recovery_codes[0]}
    assert (await fresh.http.post("/api/auth/two-step/verify", json=code)).status_code == 204
    assert fresh.http.cookies["vr_session"] != old_cookie
    assert (await fresh.http.get(f"/api/workspaces/{workspace}/members")).status_code == 200

    # A recovery code works once
    again = world.person()
    again.email = boss.email
    await again.login()
    assert (await again.http.post("/api/auth/two-step/verify", json=code)).status_code == 400


async def test_an_authenticator_code_works_once(world, operator):
    import pyotp

    again = world.person()
    again.email = operator.email
    await again.login()
    used = pyotp.TOTP(operator.secret)
    import time

    now = int(time.time())
    for moment in (now - 30, now):
        answer = await again.http.post("/api/auth/two-step/verify", json={"code": used.at(moment)})
        assert answer.status_code == 400


async def test_repeated_guesses_are_blocked(world, operator):
    target = world.person()
    target.email = operator.email
    codes = [(await target.login("wrong-password-1")).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]
    assert (await target.login()).status_code == 429


async def test_unknown_and_wrong_look_the_same(world, operator):
    stranger, known = world.person(), world.person()
    known.email = operator.email
    first, second = await stranger.login(), await known.login("wrong-password-1")
    assert (first.status_code, first.json()) == (second.status_code, second.json())

    answer = await stranger.http.post("/api/auth/forgot-password", json={"email": stranger.email})
    assert answer.status_code == 202
    assert world.mail_count(stranger.email) == 0


async def test_password_reset_ends_sessions_and_works_once(world, operator):
    workspace, boss = await world.workspace(operator)
    person = await world.join(boss, workspace, "staff")
    visitor = world.person()
    await visitor.http.post("/api/auth/forgot-password", json={"email": person.email})
    body = {"token": world.mail_token(person.email), "password": "another-good-phrase"}
    assert (await visitor.http.post("/api/auth/reset-password", json=body)).status_code == 204
    assert (await person.http.get("/api/auth/me")).status_code == 401
    assert (await person.login()).status_code == 401
    assert (await person.login("another-good-phrase")).status_code == 204
    again = await visitor.http.post("/api/auth/reset-password", json=body)
    assert again.json()["detail"] == "reset_link_invalid"


async def test_invitations_work_once_and_can_be_cancelled(world, operator):
    workspace, boss = await world.workspace(operator)
    person = await world.join(boss, workspace, "client")
    used = {"token": world.mail_token(person.email), "password": PASSWORD}
    stranger = world.person()
    answer = await stranger.http.post("/api/auth/invitation/accept", json=used)
    assert answer.json()["detail"] == "invitation_invalid"

    late = world.person()
    base = f"/api/workspaces/{workspace}/invitations"
    sent = await boss.http.post(base, json={"email": late.email, "role": "staff"})
    token = {"token": world.mail_token(late.email)}
    assert (await late.http.post("/api/auth/invitation", json=token)).status_code == 200
    assert (await boss.http.delete(f"{base}/{sent.json()['id']}")).status_code == 204
    assert (await late.http.post("/api/auth/invitation", json=token)).status_code == 400


async def test_existing_account_must_sign_in_to_accept(world, operator):
    first, boss = await world.workspace(operator, "First")
    second, other = await world.workspace(operator, "Second")
    person = await world.join(boss, first, "client")
    await other.http.post(
        f"/api/workspaces/{second}/invitations", json={"email": person.email, "role": "staff"}
    )
    body = {"token": world.mail_token(person.email), "password": "attacker-phrase-1"}
    stranger = world.person()
    answer = await stranger.http.post("/api/auth/invitation/accept", json=body)
    assert (answer.status_code, answer.json()["detail"]) == (409, "sign_in_first")
    assert (await person.http.post("/api/auth/invitation/accept", json=body)).status_code == 204
    assert len((await person.http.get("/api/auth/me")).json()["workspaces"]) == 2
    assert (await person.login()).status_code == 204  # the password did not change


async def test_logout_ends_the_session(world, operator):
    cookie = operator.http.cookies["vr_session"]
    assert (await operator.http.post("/api/auth/logout")).status_code == 204
    operator.http.cookies.set("vr_session", cookie)
    assert (await operator.http.get("/api/auth/me")).status_code == 401


async def test_other_sites_cannot_use_the_cookie(world, operator):
    answer = await operator.http.post(
        "/api/auth/logout", headers={"Origin": "https://evil.example"}
    )
    assert answer.status_code == 403
    assert (await operator.http.get("/api/auth/me")).status_code == 200


async def test_secrets_are_not_stored_or_repeated(world, operator, database):
    async with database.session() as session:
        user = await session.scalar(select(User).where(User.email == operator.email))
        tokens = (
            await session.scalars(select(AccessToken.token).where(AccessToken.user_id == user.id))
        ).all()
        codes = (
            await session.execute(
                text("SELECT code_hash FROM recovery_codes WHERE user_id = :id"),
                {"id": str(user.id) if database.engine.dialect.name == "sqlite" else user.id},
            )
        ).all()
    assert operator.secret not in user.totp_secret
    assert operator.http.cookies["vr_session"] not in tokens
    assert len(codes) == 10 and operator.recovery_codes[0] not in str(codes)

    answer = await operator.http.post(
        "/api/auth/login", json={"email": "not-an-email", "password": "my-secret-phrase"}
    )
    assert answer.status_code == 422
    assert "my-secret-phrase" not in answer.text
