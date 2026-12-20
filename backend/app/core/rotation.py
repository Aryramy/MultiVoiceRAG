"""Re-encrypt every stored secret with the current master key.

Safe to run again. Workspace data is reached one workspace at a time, so row-level
security stays on.
"""

from dataclasses import dataclass

from sqlalchemy import select, update

from app.core.crypto import SecretBox
from app.core.secrets_context import provider_key_context, totp_context
from app.db.models import ProviderKey, User, Workspace
from app.db.session import Database, Scope


@dataclass
class Result:
    rotated: int = 0
    failed: int = 0


async def rotate(database: Database, box: SecretBox) -> Result:
    result = Result()
    old = f"{box.current_prefix}%"

    async with database.session() as session:
        rows = await session.execute(
            select(User.id, User.totp_secret).where(
                User.totp_secret.is_not(None), User.totp_secret.not_like(old)
            )
        )
        for user_id, stored in rows.all():
            sealed = _reseal(box, stored, totp_context(user_id), result)
            if sealed:
                # Only if unchanged, so a secret replaced meanwhile is not overwritten.
                changed = await session.execute(
                    update(User)
                    .where(User.id == user_id, User.totp_secret == stored)
                    .values(totp_secret=sealed)
                )
                result.rotated += changed.rowcount
        await session.commit()

    async with database.session(Scope(operator=True)) as session:
        workspaces = (await session.scalars(select(Workspace.id))).all()

    for workspace_id in workspaces:
        async with database.session(Scope(workspace_id=workspace_id)) as session:
            rows = await session.execute(
                select(ProviderKey.id, ProviderKey.secret).where(ProviderKey.secret.not_like(old))
            )
            for key_id, stored in rows.all():
                context = provider_key_context(workspace_id, key_id)
                sealed = _reseal(box, stored, context, result)
                if sealed:
                    changed = await session.execute(
                        update(ProviderKey)
                        .where(ProviderKey.id == key_id, ProviderKey.secret == stored)
                        .values(secret=sealed, key_version=box.version)
                    )
                    result.rotated += changed.rowcount
            await session.commit()
    return result


def _reseal(box: SecretBox, stored: str, context: str, result: Result) -> str | None:
    try:
        return box.encrypt(box.decrypt(stored, context), context)
    except Exception:
        # Unknown version or damaged value. Counted and reported, never printed.
        result.failed += 1
        return None
