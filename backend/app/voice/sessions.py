"""Voice sessions: one member, one LiveKit room, one worker, and the tokens each of them holds.

- The member's room token opens one room and lasts just long enough to join it.
- The worker's room token opens the same room.
- The worker's session token reaches this one session through the API. Only its hash is stored.
  It lasts a few minutes, and is renewed only while the member still belongs to the workspace.

The LiveKit secret stays here in the API. A room's name is the session's random ID, so it says
nothing about who is in it.
"""

import asyncio
import hashlib
import hmac
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.db.models import Membership, Role, User, VoiceSession, Workspace
from app.db.session import Database, Scope
from app.voice.protocol import TOKEN_SECONDS

# To join. LiveKit keeps a joined participant's token fresh by itself.
JOIN_SECONDS = 120
# How long a new session waits for a worker.
WAITING_SECONDS = 60


class VoiceBusy(Exception):
    """As many sessions are open as this instance allows."""


@dataclass(frozen=True)
class Claimed:
    workspace_id: uuid.UUID
    session_id: uuid.UUID
    token: str


@dataclass(frozen=True)
class Seat:
    """What a valid session token stands for, looked up afresh each time."""

    workspace_id: uuid.UUID
    session_id: uuid.UUID
    user_id: uuid.UUID
    role: Role
    language: str
    conversation_id: uuid.UUID | None


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def room_name(session_id: uuid.UUID) -> str:
    return f"voice-{session_id}"


def room_token(settings: Settings, session_id: uuid.UUID, who: str) -> str:
    """`who` is "member" or "worker". Both speak and listen in this one room, and nothing else."""
    now = int(time.time())
    return jwt.encode(
        {
            "iss": settings.livekit_api_key,
            "sub": f"{who}-{session_id}",
            "nbf": now - 10,
            "exp": now + JOIN_SECONDS,
            "video": {
                "room": room_name(session_id),
                "roomJoin": True,
                "canPublish": True,
                "canPublishSources": ["microphone"],
                "canPublishData": True,
                "canSubscribe": True,
            },
        },
        settings.livekit_api_secret.get_secret_value(),
        algorithm="HS256",
    )


class VoiceSessions:
    def __init__(self, database: Database, settings: Settings) -> None:
        self.database, self.settings = database, settings
        self._started = asyncio.Event()

    async def _workspaces(self) -> list[uuid.UUID]:
        async with self.database.session(Scope(operator=True)) as session:
            return list(await session.scalars(select(Workspace.id)))

    async def _open_count(self) -> int:
        # One workspace at a time, so row-level security stays on.
        total = 0
        for workspace_id in await self._workspaces():
            async with self.database.session(Scope(workspace_id)) as session:
                total += await session.scalar(
                    select(func.count())
                    .select_from(VoiceSession)
                    .where(VoiceSession.expires_at > datetime.now(UTC))
                )
        return total

    async def start(
        self,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        language: str,
        conversation_id: uuid.UUID | None,
    ) -> uuid.UUID:
        """A new session for this member, which ends the one they had."""
        now = datetime.now(UTC)
        session_id = uuid.uuid4()
        async with self.database.session(Scope(workspace_id, user_id)) as session:
            await session.execute(
                delete(VoiceSession)
                .where((VoiceSession.user_id == user_id) | (VoiceSession.expires_at <= now))
                .execution_options(synchronize_session=False)
            )
            await session.commit()
        if await self._open_count() >= self.settings.voice_sessions_max:
            raise VoiceBusy
        async with self.database.session(Scope(workspace_id, user_id)) as session:
            session.add(
                VoiceSession(
                    id=session_id,
                    user_id=user_id,
                    conversation_id=conversation_id,
                    language=language,
                    expires_at=now + timedelta(seconds=WAITING_SECONDS),
                    ends_at=now + timedelta(minutes=self.settings.voice_session_minutes),
                )
            )
            try:
                await session.commit()
            except IntegrityError:
                # The same member started another one at the same moment.
                raise VoiceBusy from None
        self._started.set()
        return session_id

    async def claim(self, wait_seconds: float) -> Claimed | None:
        """The next session without a worker. Waits for one, but not for long."""
        until = time.monotonic() + wait_seconds
        while True:
            self._started.clear()
            for workspace_id in await self._workspaces():
                if claimed := await self._claim_in(workspace_id):
                    return claimed
            left = until - time.monotonic()
            if left <= 0:
                return None
            try:
                # Looks again now and then: another API process may have started a session.
                async with asyncio.timeout(min(left, 2)):
                    await self._started.wait()
            except TimeoutError:
                pass

    async def _claim_in(self, workspace_id: uuid.UUID) -> Claimed | None:
        now = datetime.now(UTC)
        free = (VoiceSession.token_hash.is_(None), VoiceSession.expires_at > now)
        async with self.database.session(Scope(workspace_id)) as session:
            waiting = (await session.scalars(select(VoiceSession.id).where(*free))).all()
            # Ends the read, so on SQLite each update below starts fresh.
            await session.commit()
            for session_id in waiting:
                token = secrets.token_urlsafe(32)
                taken = await session.execute(
                    update(VoiceSession)
                    .where(VoiceSession.id == session_id, *free)
                    .values(
                        token_hash=_hash(token), expires_at=now + timedelta(seconds=TOKEN_SECONDS)
                    )
                    .execution_options(synchronize_session=False)
                )
                await session.commit()
                if taken.rowcount == 1:
                    return Claimed(workspace_id, session_id, token)
        return None

    async def seat(
        self, workspace_id: uuid.UUID, session_id: uuid.UUID, token: str, renew: bool = False
    ) -> Seat | None:
        """Who this token speaks for now, or None: wrong, expired, ended, or the member has left
        the workspace. The role is the member's current one."""
        now = datetime.now(UTC)
        async with self.database.session(Scope(workspace_id)) as session:
            row = await session.scalar(
                select(VoiceSession).where(
                    VoiceSession.id == session_id,
                    VoiceSession.expires_at > now,
                    VoiceSession.ends_at > now,
                )
            )
            if row is None or not hmac.compare_digest(row.token_hash or "", _hash(token)):
                return None
            role = await session.scalar(
                select(Membership.role)
                .join(User, User.id == Membership.user_id)
                .where(Membership.user_id == row.user_id, User.is_active)
            )
            if role is None:
                return None
            seat = Seat(
                workspace_id, row.id, row.user_id, Role(role), row.language, row.conversation_id
            )
            until = min(now + timedelta(seconds=TOKEN_SECONDS), row.ends_at)
            # Ends the read, so on SQLite the update below starts fresh.
            await session.commit()
            if renew:
                await session.execute(
                    update(VoiceSession)
                    .where(VoiceSession.id == session_id)
                    .values(expires_at=until)
                    .execution_options(synchronize_session=False)
                )
                await session.commit()
            return seat

    async def joined_conversation(self, seat: Seat, conversation_id: uuid.UUID) -> None:
        """The first question made a conversation; the next ones belong to it."""
        async with self.database.session(Scope(seat.workspace_id, seat.user_id)) as session:
            await session.execute(
                update(VoiceSession)
                .where(VoiceSession.id == seat.session_id)
                .values(conversation_id=conversation_id)
                .execution_options(synchronize_session=False)
            )
            await session.commit()

    async def end(
        self, workspace_id: uuid.UUID, session_id: uuid.UUID, user_id: uuid.UUID | None = None
    ) -> bool:
        """With `user_id`, only that member's own session."""
        mine = (VoiceSession.user_id == user_id,) if user_id is not None else ()
        async with self.database.session(Scope(workspace_id)) as session:
            ended = await session.execute(
                delete(VoiceSession)
                .where(VoiceSession.id == session_id, *mine)
                .execution_options(synchronize_session=False)
            )
            await session.commit()
            return ended.rowcount == 1
