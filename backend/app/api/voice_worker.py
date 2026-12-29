"""The voice worker's way in. A worker has no cookie, no database and no customer key: it takes
waiting sessions with the worker secret, and reaches each one with that session's own token.

Questions go to `VoiceTurn`, so voice has no other way to an answer. Every question looks the
session and the member's role up again. A lost connection counts as an interruption.

`app.voice.protocol` describes the messages.
"""

import asyncio
import hmac
import json
import logging
import time
import uuid
from contextlib import aclosing
from typing import Annotated

import anyio
from fastapi import APIRouter, Header, Request, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from app.api.deps import Services, ServicesDep
from app.core.errors import fail
from app.rag.pipeline import Asker, CitedPassage
from app.voice.protocol import CLAIM_WAIT_SECONDS, HEARD_RATE, SAMPLE_BYTES, TOKEN_SECONDS
from app.voice.sessions import Seat, room_token
from app.voice.turn import (
    MAX_HEARD_SECONDS,
    Audio,
    Done,
    Event,
    Failed,
    Heard,
    NotHeard,
    Say,
    SayEnd,
    VoiceTurn,
)

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/voice-worker", tags=["voice worker"])

# One sample more than a turn accepts: the turn then refuses it as too long, and no more is kept.
MAX_HEARD_BYTES = (MAX_HEARD_SECONDS * HEARD_RATE + 1) * SAMPLE_BYTES
REFUSED = 1008
CLAIM_STEP_SECONDS = 1


def _bearer(header: str | None) -> str:
    scheme, _, token = (header or "").partition(" ")
    return token if scheme.lower() == "bearer" else ""


async def _gone(request: Request) -> None:
    """`request.is_disconnected` never notices it behind the app's middleware."""
    while (await request.receive())["type"] != "http.disconnect":
        pass


class ClaimOut(BaseModel):
    workspace_id: uuid.UUID
    session_id: uuid.UUID
    token: str
    url: str
    room_token: str


@router.post("/claim", response_model=None)
async def claim(
    request: Request,
    services: ServicesDep,
    authorization: Annotated[str | None, Header()] = None,
) -> ClaimOut | Response:
    """The next session that waits for a worker, or 204 after a while without one."""
    secret = services.settings.voice_worker_secret.get_secret_value()
    given = _bearer(authorization)
    if not secret or not hmac.compare_digest(given.encode(), secret.encode()):
        raise fail(401, "not_signed_in")
    claimed = None
    until = time.monotonic() + CLAIM_WAIT_SECONDS
    gone = asyncio.create_task(_gone(request))
    try:
        # In short steps, so a session is not given to a worker that has gone.
        while claimed is None and time.monotonic() < until and not gone.done():
            claimed = await services.voice_sessions.claim(CLAIM_STEP_SECONDS)
    finally:
        gone.cancel()
        await asyncio.gather(gone, return_exceptions=True)
    if claimed is None:
        return Response(status_code=204)
    log.info("Voice session taken: %s", claimed.session_id)
    return ClaimOut(
        workspace_id=claimed.workspace_id,
        session_id=claimed.session_id,
        token=claimed.token,
        url=services.settings.livekit_url,
        room_token=room_token(services.settings, claimed.session_id, "worker"),
    )


def _cited(passage: CitedPassage) -> dict:
    return {
        "marker": passage.number,
        "document_id": str(passage.document_id),
        "title": passage.title,
        "sheet": passage.sheet,
        "page_start": passage.page_start,
        "page_end": passage.page_end,
    }


def _message(event: Event) -> dict:
    match event:
        case NotHeard():
            return {"type": "not_heard"}
        case Heard():
            return {
                "type": "heard",
                "conversation_id": str(event.conversation_id),
                "text": event.text,
            }
        case Say():
            citations = [_cited(p) for p in event.citations]
            return {
                "type": "say",
                "number": event.number,
                "text": event.text,
                "citations": citations,
            }
        case SayEnd():
            return {"type": "say_end", "number": event.number}
        case Failed():
            return {"type": "failed", "code": event.code}
        case Done():
            return {
                "type": "done",
                "message_id": str(event.message_id) if event.message_id else None,
            }
    raise TypeError(type(event).__name__)


class Question:
    """One `ask`. It can be interrupted before its turn exists."""

    def __init__(self, pcm: bytes) -> None:
        self.pcm = pcm
        self.turn: VoiceTurn | None = None
        self.interrupted = False
        self.task: asyncio.Task | None = None

    def interrupt(self) -> None:
        self.interrupted = True
        if self.turn is not None:
            self.turn.interrupt()

    def played(self, number: int) -> None:
        if self.turn is not None:
            self.turn.played(number)


class Connection:
    def __init__(self, socket: WebSocket, services: Services, seat: Seat, token: str) -> None:
        self.socket, self.services, self.seat, self.token = socket, services, seat, token
        self.conversation_id = seat.conversation_id
        self.heard = bytearray()
        self.question: Question | None = None

    async def _look_up(self, renew: bool = False) -> Seat | None:
        return await self.services.voice_sessions.seat(
            self.seat.workspace_id, self.seat.session_id, self.token, renew
        )

    async def run(self) -> None:
        try:
            while True:
                # A worker that stops renewing loses the session, also if it stays connected.
                async with asyncio.timeout(TOKEN_SECONDS):
                    message = await self.socket.receive()
                if message["type"] == "websocket.disconnect":
                    return
                if (pcm := message.get("bytes")) is not None:
                    self.heard += pcm[: MAX_HEARD_BYTES - len(self.heard)]
                elif not await self._control(json.loads(message["text"])):
                    return
        except (TimeoutError, WebSocketDisconnect):
            return
        except (ValueError, KeyError, TypeError, AttributeError):
            log.warning("Voice worker sent a bad message: %s", self.seat.session_id)
        finally:
            with anyio.CancelScope(shield=True):
                await self._stop()

    async def _stop(self) -> None:
        if self.question is not None:
            self.question.interrupt()
            await asyncio.gather(self.question.task, return_exceptions=True)
        await self.services.voice_sessions.end(self.seat.workspace_id, self.seat.session_id)

    async def _control(self, message: dict) -> bool:
        """False ends the connection."""
        match message["type"]:
            case "ask":
                pcm, self.heard = bytes(self.heard), bytearray()
                before = self.question
                if before is not None:
                    # One question at a time. A new one always ends the answer before it.
                    before.interrupt()
                self.question = Question(pcm)
                self.question.task = asyncio.create_task(self._answer(self.question, before))
            case "discard":
                self.heard.clear()
            case "played":
                if self.question is not None:
                    self.question.played(int(message["number"]))
            case "interrupt":
                if self.question is not None:
                    self.question.interrupt()
            case "renew":
                return await self._look_up(renew=True) is not None
            case _:
                raise ValueError
        return True

    async def _answer(self, question: Question, before: Question | None) -> None:
        if before is not None:
            await asyncio.gather(before.task, return_exceptions=True)
        try:
            seat = await self._look_up()
            if seat is None:
                await self.socket.close(REFUSED)
                return
            if not question.interrupted:
                await self._turn(question, seat)
            await self.socket.send_json({"type": "end"})
        except (WebSocketDisconnect, RuntimeError):
            # The worker went away. What was played is already saved.
            return
        except Exception as error:
            log.error("Voice connection failed: %s", type(error).__name__)
            await self.socket.close(1011)

    async def _turn(self, question: Question, seat: Seat) -> None:
        asker = Asker(seat.workspace_id, seat.user_id, seat.role, seat.language)
        services = self.services
        question.turn = VoiceTurn(
            services.database, services.pipeline, services.voices, asker, self.conversation_id
        )
        async with aclosing(question.turn.run(question.pcm)) as events:
            async for event in events:
                if isinstance(event, Audio):
                    await self.socket.send_bytes(event.pcm)
                    continue
                if isinstance(event, Heard) and event.conversation_id != self.conversation_id:
                    self.conversation_id = event.conversation_id
                    await services.voice_sessions.joined_conversation(seat, event.conversation_id)
                await self.socket.send_json(_message(event))


@router.websocket("/workspaces/{workspace_id}/sessions/{session_id}")
async def connect(socket: WebSocket, workspace_id: uuid.UUID, session_id: uuid.UUID) -> None:
    services: Services = socket.app.state.services
    token = _bearer(socket.headers.get("authorization"))
    # Browsers always send Origin here, and no browser has any business on this address.
    seat = None
    if "origin" not in socket.headers and token:
        seat = await services.voice_sessions.seat(workspace_id, session_id, token, renew=True)
    if seat is None:
        await socket.close(REFUSED)
        return
    await socket.accept()
    await Connection(socket, services, seat, token).run()
    log.info("Voice session ended: %s", session_id)
    try:
        await socket.close()
    except RuntimeError:
        pass  # already closed by the other side
