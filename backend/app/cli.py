"""Operator commands.

python -m app.cli create-operator you@example.com
    No password is typed or printed. The operator gets a link to choose one.
python -m app.cli rotate-keys
    After changing the master key, re-encrypt what the old one protected.
"""

import argparse
import asyncio
import secrets

from fastapi_users.exceptions import UserAlreadyExists

from app.adapters.mailer import build_mailer
from app.core.config import Settings
from app.core.crypto import build_box
from app.core.rotation import Result, rotate
from app.core.users import NewUser, UserManager
from app.db.session import Database


async def create_operator(settings: Settings, email: str) -> bool:
    database = Database(settings.database_url)
    try:
        async with database.session() as session:
            manager = UserManager(session, settings, build_mailer(settings))
            account = NewUser(
                email=email,
                password=secrets.token_urlsafe(48),
                is_superuser=True,
                is_verified=True,
            )
            try:
                user = await manager.create(account)
            except UserAlreadyExists:
                return False
            await manager.forgot_password(user)
            return True
    finally:
        await database.close()


async def rotate_keys(settings: Settings) -> Result:
    database = Database(settings.database_url)
    try:
        return await rotate(database, build_box(settings))
    finally:
        await database.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("create-operator").add_argument("email")
    commands.add_parser("rotate-keys", help="Re-encrypt secrets with the current master key")
    args = parser.parse_args()
    settings = Settings()
    if args.command == "rotate-keys":
        result = asyncio.run(rotate_keys(settings))
        print(f"Re-encrypted: {result.rotated}. Still on an old key: {result.failed}.")
        if result.failed:
            raise SystemExit("Keep the old master keys: some values could not be read.")
        return
    if not asyncio.run(create_operator(settings, args.email)):
        raise SystemExit("That email already has an account.")
    where = "by email" if settings.hosted else f"to {settings.data_dir / 'outbox'}"
    print(f"Operator created. The link to choose a password was sent {where}.")


if __name__ == "__main__":
    main()
