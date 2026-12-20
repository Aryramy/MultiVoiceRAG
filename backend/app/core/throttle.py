"""Limits repeated sign-in attempts. Addresses and emails are stored only as keyed hashes."""

import hashlib
import hmac
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import fail
from app.db.models import SignInAttempt


class Throttle:
    def __init__(self, session: AsyncSession, settings: Settings) -> None:
        self.session = session
        self.settings = settings

    def _key(self, kind: str, value: str) -> str:
        secret = self.settings.secret_key.get_secret_value().encode()
        return hmac.new(secret, f"{kind}:{value.lower()}".encode(), hashlib.sha256).hexdigest()

    async def check(self, kind: str, account: str, address: str) -> None:
        """Count the attempt before checking it, so parallel guesses cannot slip through."""
        since = datetime.now(UTC) - timedelta(minutes=self.settings.attempt_window_minutes)
        limits = {
            self._key(kind, account): self.settings.attempts_per_account,
            self._key(f"{kind}-address", address): self.settings.attempts_per_address,
        }
        await self.session.execute(delete(SignInAttempt).where(SignInAttempt.created_at < since))
        self.session.add_all(SignInAttempt(key_hash=key) for key in limits)
        await self.session.commit()
        over = False
        for key, limit in limits.items():
            used = await self.session.scalar(
                select(func.count())
                .select_from(SignInAttempt)
                .where(SignInAttempt.key_hash == key, SignInAttempt.created_at >= since)
            )
            over = over or used > limit
        # Hand the connection back: checking a password is slow, and background work needs its own.
        await self.session.commit()
        if over:
            raise fail(429, "too_many_attempts")

    async def clear(self, kind: str, account: str) -> None:
        key = self._key(kind, account)
        await self.session.execute(delete(SignInAttempt).where(SignInAttempt.key_hash == key))
        await self.session.commit()
