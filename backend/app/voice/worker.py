"""The voice worker: carries sound between a member's LiveKit room and the API.

    python -m app.voice.worker

It decides nothing about answers. It holds no customer key and no database address: it has the
worker secret, and for each session a token that the API made for that session alone. It must
never import the settings, the database or the providers; a test checks that.

The member's client says when speech starts and stops, over the room's data channel:

  speech_start, speech_end    push-to-talk or hands-free, the worker cannot tell which
  interrupt                   stop talking, without a new question

The client is told `ready`, then for each question what the API sends (see `app.voice.protocol`)
without the audio, and `stopped` when an answer was cut short.

Sound stays in memory. Logs hold IDs, counts and error types only.
"""

import asyncio
import contextlib
import json
import logging
from collections import deque
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

import httpx
from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from websockets.asyncio.client import ClientConnection
from websockets.asyncio.client import connect as connect_socket
from websockets.exceptions import ConnectionClosed

from app.voice.protocol import (
    CLAIM_PATH,
    CLAIM_WAIT_SECONDS,
    HEARD_RATE,
    RENEW_SECONDS,
    SAMPLE_BYTES,
    SPOKEN_RATE,
    session_path,
)

log = logging.getLogger(__name__)

LOCAL_SECRET = Path(__file__).resolve().parents[3] / "var" / "voice-worker.secret"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}

# Sound from just before `speech_start` is kept: the client waits up to about 0.6 s, to be sure that
# it is speech, and the message can overtake the sound.
BEFORE_SPEECH_SECONDS = 0.8
# For the same reason the last of the sound arrives after `speech_end`.
AFTER_SPEECH_SECONDS = 0.2
# From the worker to the member's ear: the network and the member's own buffer. A sentence cut
# short within this time does not count as played.
PLAYED_MARGIN_SECONDS = 0.3
# Short, so an interruption is quick.
PIECE_BYTES = SPOKEN_RATE * SAMPLE_BYTES // 20
MEMBER_JOIN_SECONDS = 60
RETRY_SECONDS = 2


class WorkerSettings(BaseSettings):
    """The worker's own few settings. It reads no .env file: that one can hold the master key."""

    model_config = SettingsConfigDict(env_prefix="VR_", env_file=None, extra="ignore")

    voice_api_url: str = "http://127.0.0.1:8000"
    voice_worker_secret: SecretStr = SecretStr("")
    voice_worker_sessions: int = Field(default=10, gt=0)

    @model_validator(mode="after")
    def _complete(self) -> "WorkerSettings":
        address = urlsplit(self.voice_api_url)
        local = address.scheme == "http" and address.hostname in LOOPBACK
        if address.scheme != "https" and not local:
            raise ValueError("VR_VOICE_API_URL must be https, except on this computer")
        if not self.voice_worker_secret.get_secret_value():
            if not (local and LOCAL_SECRET.exists()):
                raise ValueError("Set VR_VOICE_WORKER_SECRET, or start the local API once")
            self.voice_worker_secret = SecretStr(LOCAL_SECRET.read_text("utf-8").strip())
        return self


class Room(Protocol):
    """A joined room with one member. `app.voice.livekit_room` is the real one."""

    # Set before joining. Both are called on the event loop.
    on_audio: Callable[[bytes], None]
    on_message: Callable[[dict], None]
    joined: asyncio.Event
    left: asyncio.Event

    async def join(self, url: str, token: str) -> None: ...

    async def play(self, pcm: bytes) -> None:
        """Queue 24 kHz sound. Waits while enough is queued already."""

    def queued_seconds(self) -> float:
        """How much queued sound has not gone out yet."""

    def silence(self) -> None:
        """Drop what is queued."""

    async def tell(self, message: dict) -> None: ...

    async def leave(self) -> None: ...


class VoiceSession:
    """One member's session, from joining the room to leaving it."""

    def __init__(self, room: Room, socket: ClientConnection) -> None:
        self.room, self.socket = room, socket
        room.on_audio, room.on_message = self._on_audio, self._on_message
        self._before: deque[bytes] = deque()
        self._before_bytes = 0
        self._speaking = False
        # What goes to the API, in order.
        self._out: asyncio.Queue[bytes | dict] = asyncio.Queue()
        # What the API sent, for the player: the question it belongs to, and the message.
        self._in: asyncio.Queue[tuple[int, bytes | dict]] = asyncio.Queue()
        # Questions asked, finished by the API, and the newest one whose answer was cut short.
        self._asked = self._ended = self._cut = 0
        self._played_out = 0.0
        self._ask_timer: asyncio.TimerHandle | None = None
        self._confirmations: set[asyncio.TimerHandle] = set()

    async def run(self) -> None:
        jobs = [
            asyncio.create_task(job())
            for job in (self._send, self._receive, self._play, self._renew, self._watch)
        ]
        try:
            done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
            for job in done:
                if (error := job.exception()) and not isinstance(error, ConnectionClosed):
                    log.error("Voice session failed: %s", type(error).__name__)
        finally:
            for timer in (self._ask_timer, *self._confirmations):
                if timer is not None:
                    timer.cancel()
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)

    # The member speaks

    def _on_audio(self, pcm: bytes) -> None:
        if self._speaking:
            self._out.put_nowait(pcm)
            return
        self._before.append(pcm)
        self._before_bytes += len(pcm)
        while self._before_bytes > BEFORE_SPEECH_SECONDS * HEARD_RATE * SAMPLE_BYTES:
            self._before_bytes -= len(self._before.popleft())

    def _on_message(self, message: dict) -> None:
        match message.get("type"):
            case "speech_start":
                self._start()
            case "speech_end":
                if self._speaking and self._ask_timer is None:
                    loop = asyncio.get_running_loop()
                    self._ask_timer = loop.call_later(AFTER_SPEECH_SECONDS, self._ask)
            case "interrupt":
                self._interrupt()

    def _start(self) -> None:
        self._interrupt()
        if self._ask_timer is not None:
            # Spoke on before the last question was sent: it is all one question.
            self._ask_timer.cancel()
            self._ask_timer = None
        if self._speaking:
            return
        self._speaking = True
        self._out.put_nowait({"type": "discard"})
        for pcm in self._before:
            self._out.put_nowait(pcm)
        self._before.clear()
        self._before_bytes = 0

    def _ask(self) -> None:
        self._ask_timer = None
        self._speaking = False
        self._asked += 1
        self._out.put_nowait({"type": "ask"})

    def _answering(self) -> bool:
        """Whether an answer is being made, or is still to be heard."""
        if self._cut == self._asked:
            return False
        waiting = self._ended < self._asked or not self._in.empty()
        return waiting or bool(self._confirmations) or self.room.queued_seconds() > 0

    def _interrupt(self) -> None:
        if not self._answering():
            return
        self._cut = self._asked
        self.room.silence()
        for timer in self._confirmations:
            timer.cancel()
        self._confirmations.clear()
        self._out.put_nowait({"type": "interrupt"})
        self._in.put_nowait((0, {"type": "stopped"}))

    # Jobs

    async def _send(self) -> None:
        while True:
            message = await self._out.get()
            await self.socket.send(message if isinstance(message, bytes) else json.dumps(message))

    async def _receive(self) -> None:
        async for message in self.socket:
            question = self._ended + 1
            if isinstance(message, str):
                message = json.loads(message)
                if message["type"] == "end":
                    self._ended = question
                    continue
            self._in.put_nowait((question, message))

    async def _play(self) -> None:
        await self.room.tell({"type": "ready"})
        while True:
            question, message = await self._in.get()
            # Question 0 is the worker's own word. Anything late of a cut answer is dropped,
            # except how it was saved.
            kind = message.get("type") if isinstance(message, dict) else "audio"
            if 0 < question <= self._cut and kind != "done":
                continue
            if kind == "audio":
                await self._sound(question, message)
            elif kind == "say_end":
                self._confirm_later(message["number"])
            else:
                await self.room.tell(message)

    async def _sound(self, question: int, pcm: bytes) -> None:
        for start in range(0, len(pcm), PIECE_BYTES):
            if question <= self._cut:
                return
            await self.room.play(pcm[start : start + PIECE_BYTES])
        if question <= self._cut:
            # Cut while the last piece was on its way in.
            self.room.silence()

    def _confirm_later(self, number: int) -> None:
        """Tell the API once the sentence has had time to be heard. The next one is queued
        meanwhile, so there is no gap between them."""

        def confirm() -> None:
            self._confirmations.discard(timer)
            self._out.put_nowait({"type": "played", "number": number})

        after = self.room.queued_seconds() + PLAYED_MARGIN_SECONDS
        timer = asyncio.get_running_loop().call_later(after, confirm)
        self._confirmations.add(timer)

    async def _renew(self) -> None:
        while True:
            await asyncio.sleep(RENEW_SECONDS)
            self._out.put_nowait({"type": "renew"})

    async def _watch(self) -> None:
        async with asyncio.timeout(MEMBER_JOIN_SECONDS):
            await self.room.joined.wait()
        await self.room.left.wait()


class Worker:
    def __init__(self, settings: WorkerSettings, new_room: Callable[[], Room]) -> None:
        self.settings, self.new_room = settings, new_room
        self.sessions: set[asyncio.Task] = set()

    async def run(self, stop: asyncio.Event) -> None:
        secret = self.settings.voice_worker_secret.get_secret_value()
        stopping = asyncio.create_task(stop.wait())
        async with httpx.AsyncClient(
            base_url=self.settings.voice_api_url,
            headers={"Authorization": f"Bearer {secret}"},
            timeout=CLAIM_WAIT_SECONDS + 10,
        ) as http:
            try:
                while not stop.is_set():
                    if len(self.sessions) >= self.settings.voice_worker_sessions:
                        await asyncio.wait(
                            {stopping, *self.sessions}, return_when=asyncio.FIRST_COMPLETED
                        )
                        continue
                    claiming = asyncio.create_task(self._claim(http))
                    await asyncio.wait({stopping, claiming}, return_when=asyncio.FIRST_COMPLETED)
                    if not claiming.done():
                        claiming.cancel()
                        await asyncio.gather(claiming, return_exceptions=True)
                    elif claimed := claiming.result():
                        task = asyncio.create_task(self._serve(claimed))
                        self.sessions.add(task)
                        task.add_done_callback(self.sessions.discard)
            finally:
                stopping.cancel()
                for task in list(self.sessions):
                    task.cancel()
                await asyncio.gather(*self.sessions, return_exceptions=True)

    async def _claim(self, http: httpx.AsyncClient) -> dict | None:
        try:
            answer = await http.post(CLAIM_PATH)
        except httpx.HTTPError as error:
            log.warning("The API cannot be reached: %s", type(error).__name__)
        else:
            if answer.status_code == 200:
                return answer.json()
            if answer.status_code == 204:
                return None
            log.warning("The API refused the worker: %d", answer.status_code)
        await asyncio.sleep(RETRY_SECONDS)
        return None

    async def _serve(self, claimed: dict) -> None:
        session_id = claimed["session_id"]
        room = self.new_room()
        log.info("Voice session started: %s", session_id)
        try:
            async with self._socket(claimed) as socket:
                session = VoiceSession(room, socket)
                await room.join(claimed["url"], claimed["room_token"])
                await session.run()
        except Exception as error:
            # Only the type: a message can hold an address with a token in it.
            log.error("Voice session failed: %s %s", session_id, type(error).__name__)
        finally:
            with contextlib.suppress(Exception):
                await room.leave()
            log.info("Voice session over: %s", session_id)

    @contextlib.asynccontextmanager
    async def _socket(self, claimed: dict) -> AsyncIterator[ClientConnection]:
        base = self.settings.voice_api_url.replace("http", "ws", 1).rstrip("/")
        async with connect_socket(
            base + session_path(claimed["workspace_id"], claimed["session_id"]),
            additional_headers={"Authorization": f"Bearer {claimed['token']}"},
            compression=None,
            # The API's sound is read at once and queued here, so it never blocks its pings.
            max_queue=None,
        ) as socket:
            yield socket


def quiet_libraries() -> None:
    """These can log addresses, tokens and network details."""
    for name in ("livekit", "websockets", "httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.CRITICAL)


async def main() -> None:
    from app.voice.livekit_room import LiveKitRoom

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    quiet_libraries()
    await Worker(WorkerSettings(), LiveKitRoom).run(asyncio.Event())


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
