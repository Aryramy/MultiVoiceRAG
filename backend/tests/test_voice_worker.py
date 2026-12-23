"""Voice sessions, their tokens, and the worker between a room and the API. The API really listens
on a port here; the room is a fake one that plays in real time. Runs on both databases.
"""

import asyncio
import contextlib
import logging
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
import uvicorn
from pydantic import ValidationError
from sqlalchemy import delete, select, update
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from app.core.config import Settings
from app.db.models import Membership, VoiceSession, Workspace
from app.db.session import Scope
from app.providers import speech
from app.voice import protocol, worker
from app.voice.speech import SimulatedVoice, recording_of
from app.voice.worker import Worker, WorkerSettings
from tests import test_voice
from tests.test_chat import HOURS, Scripted, site  # noqa: F401 (site is a fixture)
from tests.test_voice import QUESTION, TWO, FixedVoices, saved_messages

SECOND = "How much does parking at the Northwind clinic cost?"


def sessions_url(site) -> str:  # noqa: F811
    return f"/api/workspaces/{site.workspace_id}/voice/sessions"


async def start(site, person=None, **body) -> dict:  # noqa: F811
    answer = await (person or site.boss).http.post(sessions_url(site), json=body)
    assert answer.status_code == 201, answer.text
    return answer.json()


async def rows(site) -> list[VoiceSession]:  # noqa: F811
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        return list(await session.scalars(select(VoiceSession)))


async def change_row(site, **values) -> None:  # noqa: F811
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        await session.execute(update(VoiceSession).values(**values))
        await session.commit()


async def until(check, seconds: float = 15) -> None:
    async with asyncio.timeout(seconds):
        while not check():
            await asyncio.sleep(0.01)


async def no_rows(site) -> None:  # noqa: F811
    async with asyncio.timeout(15):
        while await rows(site):
            await asyncio.sleep(0.02)


async def voice_ready(site, *documents) -> None:  # noqa: F811
    """Without sessions of earlier tests: they are taken and counted across workspaces, and the
    tests share one database."""
    database = site.services.database
    async with database.session(Scope(operator=True)) as session:
        workspaces = list(await session.scalars(select(Workspace.id)))
    for workspace_id in workspaces:
        async with database.session(Scope(workspace_id)) as session:
            await session.execute(delete(VoiceSession))
            await session.commit()
    await test_voice.voice_ready(site, *documents)


@contextlib.asynccontextmanager
async def listening(app):
    """The app on a free port of this computer."""
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_config=None, lifespan="off")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    await until(lambda: server.started)
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        await task


class FakeRoom:
    """Plays in real time, as LiveKit does, and keeps what it was given."""

    def __init__(self) -> None:
        self.joined, self.left = asyncio.Event(), asyncio.Event()
        self.told: list[dict] = []
        self.sound = bytearray()
        self.silenced = 0
        self.gone = False
        self._ends = 0.0

    async def join(self, url: str, token: str) -> None:
        self.url, self.token = url, token
        self.joined.set()

    async def play(self, pcm: bytes) -> None:
        while self.queued_seconds() > 0.4:
            await asyncio.sleep(0.01)
        self.sound += pcm
        seconds = len(pcm) / (protocol.SPOKEN_RATE * protocol.SAMPLE_BYTES)
        self._ends = max(self._ends, time.monotonic()) + seconds

    def queued_seconds(self) -> float:
        return max(self._ends - time.monotonic(), 0.0)

    def silence(self) -> None:
        self.silenced += 1
        self._ends = 0.0

    async def tell(self, message: dict) -> None:
        self.told.append(message)

    async def leave(self) -> None:
        self.gone = True

    # The member's side

    def say(self, text: str) -> None:
        self.on_message({"type": "speech_start"})
        pcm = recording_of(text)
        for at in range(0, len(pcm), 640):
            self.on_audio(pcm[at : at + 640])
        self.on_message({"type": "speech_end"})

    def heard(self, kind: str) -> list[dict]:
        return [m for m in self.told if m["type"] == kind]


@pytest.fixture
async def stage(site, app, settings):  # noqa: F811
    """The API on a port, and a worker whose rooms are kept."""
    rooms: list[FakeRoom] = []

    def new_room() -> FakeRoom:
        rooms.append(FakeRoom())
        return rooms[-1]

    async with listening(app) as url:
        own = WorkerSettings(voice_api_url=url, voice_worker_secret=settings.voice_worker_secret)
        stop = asyncio.Event()
        running = Worker(own, new_room)
        task = asyncio.create_task(running.run(stop))

        async def enter(**body) -> FakeRoom:
            count = len(rooms)
            await start(site, **body)
            await until(lambda: len(rooms) > count and rooms[-1].heard("ready"))
            return rooms[-1]

        site.enter, site.running, site.url = enter, running, url
        yield site
        stop.set()
        await task


# Tokens


async def test_a_members_token_opens_one_room_for_a_short_time(site, settings):  # noqa: F811
    await voice_ready(site)
    opened = await start(site)
    grants = jwt.decode(
        opened["token"], settings.livekit_api_secret.get_secret_value(), algorithms=["HS256"]
    )
    assert opened["url"] == settings.livekit_url
    assert grants["exp"] - time.time() <= 120
    assert grants["video"] == {
        "room": f"voice-{opened['id']}",
        "roomJoin": True,
        "canPublish": True,
        "canPublishSources": ["microphone"],
        "canPublishData": True,
        "canSubscribe": True,
    }
    # Neither the person nor the workspace can be read from it.
    assert site.workspace_id not in str(grants) and "@" not in str(grants)


async def test_only_a_hash_of_the_workers_token_is_stored(site):  # noqa: F811
    await voice_ready(site)
    opened = await start(site)
    claimed = await site.services.voice_sessions.claim(0)
    assert str(claimed.session_id) == opened["id"]
    row = (await rows(site))[0]
    assert row.token_hash and claimed.token not in row.token_hash
    # Taken once.
    assert await site.services.voice_sessions.claim(0) is None


async def test_the_worker_secret_is_needed_to_take_sessions(stage, settings):
    http = stage.boss.http
    for header in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic x"}):
        refused = await http.post(protocol.CLAIM_PATH, headers=header)
        assert (refused.status_code, refused.json()["detail"]) == (401, "not_signed_in")


async def test_a_session_token_reaches_its_own_session_only(site, app):  # noqa: F811
    await voice_ready(site)
    staff = await site.world.join(site.boss, site.workspace_id, "staff")
    other_workspace, _ = await site.world.workspace(site.operator, "Other")
    await start(site)
    first = await site.services.voice_sessions.claim(0)
    await start(site, staff)
    second = await site.services.voice_sessions.claim(0)
    async with listening(app) as url:
        base = url.replace("http", "ws", 1)

        async def refused(workspace_id, session_id, token, **headers) -> bool:
            path = protocol.session_path(str(workspace_id), str(session_id))
            headers |= {"Authorization": f"Bearer {token}"} if token else {}
            try:
                async with connect(base + path, additional_headers=headers):
                    return False
            except InvalidStatus as error:
                return error.response.status_code == 403

        ours = first.workspace_id
        assert await refused(ours, first.session_id, second.token)
        assert await refused(ours, first.session_id, "")
        assert await refused(other_workspace, first.session_id, first.token)
        assert await refused(ours, uuid.uuid4(), first.token)
        # A web page can never use this address, not even with the right token.
        assert await refused(ours, first.session_id, first.token, Origin="https://evil.example")
        await change_row(site, expires_at=datetime.now(UTC) - timedelta(seconds=1))
        assert await refused(ours, first.session_id, first.token)
        await change_row(site, expires_at=datetime.now(UTC) + timedelta(seconds=60))
        assert not await refused(ours, first.session_id, first.token)


async def test_renewing_never_passes_the_longest_session(site):  # noqa: F811
    await voice_ready(site)
    await start(site)
    claimed = await site.services.voice_sessions.claim(0)
    seat = site.services.voice_sessions.seat
    end = datetime.now(UTC) + timedelta(seconds=30)
    await change_row(site, ends_at=end)
    assert await seat(claimed.workspace_id, claimed.session_id, claimed.token, renew=True)
    assert (await rows(site))[0].expires_at == end
    await change_row(site, ends_at=datetime.now(UTC) - timedelta(seconds=1))
    assert await seat(claimed.workspace_id, claimed.session_id, claimed.token) is None


async def test_one_session_each_and_a_limit_for_all(site, settings):  # noqa: F811
    await voice_ready(site)
    staff = await site.world.join(site.boss, site.workspace_id, "staff")
    first = await start(site)
    second = await start(site)
    assert [str(r.id) for r in await rows(site)] == [second["id"]] != [first["id"]]
    settings.voice_sessions_max = 0
    busy = await staff.http.post(sessions_url(site), json={})
    assert (busy.status_code, busy.json()["detail"]) == (409, "voice_busy")
    settings.voice_sessions_max = 10
    # Someone else's session cannot be ended.
    other = await staff.http.delete(f"{sessions_url(site)}/{second['id']}")
    assert other.status_code == 404
    assert (await site.boss.http.delete(f"{sessions_url(site)}/{second['id']}")).status_code == 204
    assert await rows(site) == []


async def test_a_session_needs_voice_set_up_and_an_own_conversation(site):  # noqa: F811
    refused = await site.boss.http.post(sessions_url(site), json={})
    assert (refused.status_code, refused.json()["detail"]) == (409, "voice_not_set_up")
    await voice_ready(site)
    unknown = {"conversation_id": str(uuid.uuid4())}
    assert (await site.boss.http.post(sessions_url(site), json=unknown)).status_code == 404
    _, stranger = await site.world.workspace(site.operator, "Other")
    assert (await stranger.http.post(sessions_url(site), json={})).status_code == 404


# A conversation


async def test_questions_are_answered_in_one_conversation(stage):
    await voice_ready(stage, (HOURS, "internal"))
    room = await stage.enter()
    room.say(QUESTION)
    await until(lambda: room.heard("done"))
    assert room.heard("heard")[0]["text"] == QUESTION
    say = [m for m in room.heard("say") if m["number"] > 0]
    assert "8:00" in say[0]["text"] and say[0]["citations"][0]["title"]
    assert room.sound and not any("audio" in m for m in room.told)
    room.say(SECOND)
    await until(lambda: len(room.heard("done")) == 2)
    messages = await saved_messages(stage)
    assert [m.role for m in messages] == ["user", "assistant"] * 2
    assert {m.source for m in messages} == {"voice"}
    assert len({m.conversation_id for m in messages}) == 1
    assert not any(m.interrupted for m in messages)
    room.left.set()
    await until(lambda: room.gone)
    await no_rows(stage)


async def test_speaking_over_the_answer_stops_it_and_asks_the_next_question(stage):
    await voice_ready(stage, (HOURS, "internal"))
    stage.services.pipeline.answers = Scripted(TWO)
    room = await stage.enter()
    room.say(QUESTION)
    # Sentence 1 has been heard, and sentence 2 is being spoken.
    await until(lambda: any(m["number"] == 2 for m in room.heard("say")))
    await asyncio.sleep(1.2)
    before = len(room.sound)
    room.on_message({"type": "speech_start"})
    assert room.silenced and room.queued_seconds() == 0
    await asyncio.sleep(0.3)
    assert len(room.sound) - before <= 2 * worker.PIECE_BYTES
    assert room.heard("stopped") == [{"type": "stopped"}]
    cut = (await saved_messages(stage))[-1]
    assert cut.interrupted and "8:00" in cut.text and "Parking" not in cut.text
    stage.services.pipeline.answers = Scripted(TWO[1:])
    for at in range(0, len(pcm := recording_of(SECOND)), 640):
        room.on_audio(pcm[at : at + 640])
    room.on_message({"type": "speech_end"})
    await until(lambda: len(room.heard("done")) == 2)
    last = (await saved_messages(stage))[-1]
    assert "Parking" in last.text and not last.interrupted


async def test_an_interruption_before_the_answer_keeps_the_question_only(stage):
    await voice_ready(stage, (HOURS, "internal"))

    class Slow(Scripted):
        async def stream(self, request):
            await asyncio.sleep(60)
            yield TWO[0]

    stage.services.pipeline.answers = Slow([])
    room = await stage.enter()
    room.say(QUESTION)
    await until(lambda: room.heard("heard"))
    room.on_message({"type": "interrupt"})
    await until(lambda: room.heard("done"))
    assert room.heard("done") == [{"type": "done", "message_id": None}]
    assert [m.role for m in await saved_messages(stage)] == ["user"]


async def test_silence_and_too_long_a_question(stage):
    await voice_ready(stage)
    room = await stage.enter()
    room.say("")
    await until(lambda: room.heard("not_heard"))
    room.on_message({"type": "speech_start"})
    for _ in range(62):
        room.on_audio(b"\x10\x27" * protocol.HEARD_RATE)
    room.on_message({"type": "speech_end"})
    await until(lambda: room.heard("failed"))
    assert room.heard("failed") == [{"type": "failed", "code": "audio_too_long"}]
    assert await saved_messages(stage) == []


async def test_sound_from_just_before_the_start_message_is_kept(stage):
    await voice_ready(stage)
    lengths = []

    class Ears(SimulatedVoice):
        async def hear(self, pcm):
            lengths.append(len(pcm))
            return ""

    stage.services.voices = FixedVoices(Ears())
    room = await stage.enter()
    second = b"\x10\x27" * protocol.HEARD_RATE
    for at in range(0, len(second), 640):
        room.on_audio(second[at : at + 640])
    room.on_message({"type": "speech_start"})
    room.on_message({"type": "speech_end"})
    # The sound that arrives after the end message belongs to the question too.
    room.on_audio(second[:3200])
    await until(lambda: lengths)
    assert lengths == [int(len(second) * worker.BEFORE_SPEECH_SECONDS) + 3200]


# Ends


async def test_a_removed_member_gets_no_further_answer(stage):
    await voice_ready(stage, (HOURS, "internal"))
    room = await stage.enter()
    async with stage.services.database.session(Scope(uuid.UUID(stage.workspace_id))) as session:
        await session.execute(delete(Membership))
        await session.commit()
    room.say(QUESTION)
    await until(lambda: room.gone)
    assert room.heard("heard") == [] and await saved_messages(stage) == []


async def test_ending_the_session_makes_the_worker_leave(stage, monkeypatch):
    monkeypatch.setattr(worker, "RENEW_SECONDS", 0.05)
    await voice_ready(stage)
    room = await stage.enter()
    row = (await rows(stage))[0]
    ended = await stage.boss.http.delete(f"{sessions_url(stage)}/{row.id}")
    assert ended.status_code == 204
    await until(lambda: room.gone)


async def test_a_worker_that_dies_keeps_what_was_played(stage):
    await voice_ready(stage, (HOURS, "internal"))
    stage.services.pipeline.answers = Scripted(TWO)
    room = await stage.enter()
    room.say(QUESTION)
    await until(lambda: any(m["number"] == 2 for m in room.heard("say")))
    await asyncio.sleep(1.2)
    for task in list(stage.running.sessions):
        task.cancel()
    await no_rows(stage)
    saved = (await saved_messages(stage))[-1]
    assert saved.interrupted and "8:00" in saved.text and "Parking" not in saved.text


async def test_a_bad_message_ends_the_connection(site, app):  # noqa: F811
    await voice_ready(site)
    async with listening(app) as url:
        for message in ("not json", "[]", '{"type": "unknown"}', '{"type": "played"}'):
            await start(site)
            claimed = await site.services.voice_sessions.claim(0)
            path = protocol.session_path(str(claimed.workspace_id), str(claimed.session_id))
            async with connect(
                url.replace("http", "ws", 1) + path,
                additional_headers={"Authorization": f"Bearer {claimed.token}"},
            ) as socket:
                if "played" in message:
                    # Without a question it means nothing, and is ignored.
                    await socket.send(message)
                    continue
                await socket.send(message)
                with pytest.raises(ConnectionClosed):
                    async with asyncio.timeout(10):
                        await socket.recv()


# What the worker may hold


def test_the_worker_never_loads_the_database_settings_or_providers():
    """Checked in a fresh process, by what importing the worker brings in."""
    code = (
        "import sys, app.voice.worker\n"
        "bad = ('app.db', 'app.core', 'app.providers', 'app.rag', 'app.api', 'sqlalchemy')\n"
        "print([m for m in sys.modules if m.startswith(bad)])"
    )
    found = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert found.stdout.strip() == "[]", found.stderr
    fields = set(WorkerSettings.model_fields)
    assert fields == {"voice_api_url", "voice_worker_secret", "voice_worker_sessions"}


def test_the_worker_uses_plain_http_on_this_computer_only():
    secret = "w" * 32
    for url in ("http://api.example.com", "ftp://127.0.0.1", "http://127.0.0.1.example.com"):
        with pytest.raises(ValidationError):
            WorkerSettings(voice_api_url=url, voice_worker_secret=secret)
    WorkerSettings(voice_api_url="https://api.example.com", voice_worker_secret=secret)


def test_the_laptop_needs_no_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "LOCAL_SECRET", tmp_path / "voice-worker.secret")
    with pytest.raises(ValidationError):
        WorkerSettings()
    api = Settings(_env_file=None, data_dir=tmp_path)
    assert WorkerSettings().voice_worker_secret == api.voice_worker_secret
    # Only for the API on this computer.
    with pytest.raises(ValidationError):
        WorkerSettings(voice_api_url="https://api.example.com")


def test_both_sides_agree_on_the_sound_format():
    for name in ("HEARD_RATE", "SPOKEN_RATE", "SAMPLE_BYTES"):
        assert getattr(protocol, name) == getattr(speech, name)


async def test_sound_words_and_tokens_reach_no_file_and_no_log(stage, caplog, settings):
    caplog.set_level(logging.INFO)
    await voice_ready(stage, (HOURS, "internal"))
    before = {p for p in settings.data_dir.rglob("*") if p.is_file()}
    room = await stage.enter()
    caplog.clear()
    room.say(QUESTION)
    await until(lambda: room.heard("done"))
    new = {p for p in settings.data_dir.rglob("*") if p.is_file()} - before
    assert new == set()
    tones = (recording_of(QUESTION)[:64], bytes(room.sound[100:164]))
    if settings.database_url.startswith("sqlite"):
        from pathlib import Path

        database = Path(settings.database_url.split("///", 1)[1])
        for path in database.parent.glob(f"{database.name}*"):
            held = path.read_bytes()
            assert not any(tone in held for tone in tones), path.name
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("app."))
    assert "transcript_ms=" in ours
    for private in ("Northwind", "8:00", "Bearer", room.token):
        assert private not in ours
