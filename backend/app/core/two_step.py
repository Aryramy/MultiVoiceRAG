"""Two-step sign-in with an authenticator app, plus single-use recovery codes."""

import hashlib
import hmac
import secrets
import time

import pyotp
from sqlalchemy import delete, or_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import SecretBox
from app.db.models import RecoveryCode, User

STEP_SECONDS = 30
RECOVERY_CODES = 10


def _context(user: User) -> str:
    return f"users.totp_secret:{user.id}"


def _hash_code(user: User, code: str) -> str:
    normalised = code.strip().lower().replace("-", "")
    return hashlib.sha256(f"{user.id}:{normalised}".encode()).hexdigest()


async def start_setup(session: AsyncSession, box: SecretBox, user: User) -> tuple[str, str]:
    secret = pyotp.random_base32()
    user.totp_secret = box.encrypt(secret, _context(user))
    await session.commit()
    uri = pyotp.TOTP(secret).provisioning_uri(name=user.email, issuer_name="VoiceRAG")
    return secret, uri


async def check_code(session: AsyncSession, box: SecretBox, user: User, code: str) -> bool:
    """Accept a code once only, allowing one step of clock difference. Caller commits."""
    if not user.totp_secret:
        return False
    totp = pyotp.TOTP(box.decrypt(user.totp_secret, _context(user)))
    now = int(time.time()) // STEP_SECONDS
    for step in (now - 1, now, now + 1):
        if hmac.compare_digest(totp.at(step * STEP_SECONDS).encode(), code.strip().encode()):
            used = await session.execute(
                update(User)
                .where(
                    User.id == user.id,
                    or_(User.totp_last_step.is_(None), User.totp_last_step < step),
                )
                .values(totp_last_step=step)
            )
            return used.rowcount == 1
    return False


async def use_recovery_code(session: AsyncSession, user: User, code: str) -> bool:
    """Caller commits."""
    used = await session.execute(
        delete(RecoveryCode).where(
            RecoveryCode.user_id == user.id, RecoveryCode.code_hash == _hash_code(user, code)
        )
    )
    return used.rowcount == 1


async def new_recovery_codes(session: AsyncSession, user: User) -> list[str]:
    """Caller commits."""
    await session.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
    codes = [f"{secrets.token_hex(5)}-{secrets.token_hex(5)}" for _ in range(RECOVERY_CODES)]
    session.add_all(RecoveryCode(user_id=user.id, code_hash=_hash_code(user, c)) for c in codes)
    return codes
