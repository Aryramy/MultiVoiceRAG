"""Migrations that change stored data, run down and up again on both databases."""

import asyncio
import uuid

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.conftest import BACKEND, PG_OWNER


def run(url: str, work):
    """`work` gets a plain connection. Alembic runs its own event loop, so these tests cannot."""

    async def go():
        engine = create_async_engine(url)
        try:
            async with engine.begin() as connection:
                return await connection.run_sync(work)
        finally:
            await engine.dispose()

    return asyncio.run(go())


def layout(connection) -> dict[str, set[str]]:
    found = inspect(connection)
    tables = set(found.get_table_names()) & {"users", "access_tokens", "recovery_codes"}
    return {t: {c["name"] for c in found.get_columns(t)} for t in tables}


@pytest.fixture
def owner_url(db_kind, db_url, tmp_path, monkeypatch) -> str:
    # On PostgreSQL the shared database, already at the newest version through `db_url`.
    url = PG_OWNER if db_kind == "postgres" else f"sqlite+aiosqlite:///{tmp_path.as_posix()}/m.db"
    monkeypatch.setenv("VR_MIGRATION_DATABASE_URL", url)
    monkeypatch.setenv("VR_DB_APP_ROLE", "voicerag_app")
    return url


def test_dropping_two_step_sign_in_keeps_accounts_and_sessions(owner_url):
    config = Config(BACKEND / "alembic.ini")
    user, token, code = uuid.uuid4(), uuid.uuid4().hex, uuid.uuid4().hex
    # SQLite stores ids as text, PostgreSQL as uuid.
    user_id = str(user) if owner_url.startswith("sqlite") else user
    values = {"id": user_id, "email": f"{user.hex}@example.com", "token": token, "code": code}

    def add(connection):
        connection.execute(
            text(
                "INSERT INTO users (id, email, hashed_password, is_active, is_superuser,"
                " is_verified, totp_secret, totp_enabled, totp_last_step)"
                " VALUES (:id, :email, 'x', true, false, true, 'v1:sealed', true, 5)"
            ),
            values,
        )
        connection.execute(
            text(
                "INSERT INTO access_tokens (token, created_at, user_id, mfa_verified)"
                " VALUES (:token, CURRENT_TIMESTAMP, :id, true)"
            ),
            values,
        )
        connection.execute(
            text("INSERT INTO recovery_codes (code_hash, user_id) VALUES (:code, :id)"), values
        )

    def kept(connection):
        return connection.execute(
            text(
                "SELECT count(*) FROM users JOIN access_tokens ON access_tokens.user_id = users.id"
                " WHERE users.email = :email AND access_tokens.token = :token"
            ),
            values,
        ).scalar()

    def remove(connection):
        connection.execute(text("DELETE FROM access_tokens WHERE token = :token"), values)
        connection.execute(text("DELETE FROM users WHERE id = :id"), values)

    try:
        command.upgrade(config, "0008")
        command.downgrade(config, "0008")
        before = run(owner_url, layout)
        assert {"totp_secret", "totp_enabled", "totp_last_step"} <= before["users"]
        assert "mfa_verified" in before["access_tokens"] and "recovery_codes" in before
        run(owner_url, add)

        command.upgrade(config, "0009")
        after = run(owner_url, layout)
        assert "recovery_codes" not in after
        assert before["users"] - after["users"] == {"totp_secret", "totp_enabled", "totp_last_step"}
        assert before["access_tokens"] - after["access_tokens"] == {"mfa_verified"}
        assert run(owner_url, kept) == 1

        # Down with accounts present, then up again.
        command.downgrade(config, "0008")
        assert run(owner_url, layout) == before
        assert run(owner_url, kept) == 1
    finally:
        command.upgrade(config, "head")
    assert run(owner_url, kept) == 1
    run(owner_url, remove)
