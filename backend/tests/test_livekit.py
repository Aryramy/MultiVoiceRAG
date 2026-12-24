"""A question, its answer and an interruption through a real LiveKit server, with the worker as a
process of its own. Needs VR_LIVEKIT_SERVER, the path of `livekit-server`, and the `voice` extra.

The voice is a test one that hears a fixed question in any sound: the simulated voice's prepared
audio does not survive real audio compression.
"""

import asyncio
import json
import math
import os
import subprocess
import sys
import time
from array import array
from pathlib import Path

import psutil
import pytest

from app.voice import protocol
from app.voice.speech import SimulatedVoice
from tests import samples
from tests.test_chat import HOURS, Scripted, site  # noqa: F401 (site is a fixture)
from tests.test_voice import QUESTION, TWO, FixedVoices, saved_messages
from tests.test_voice_worker import listening, no_rows, start, until, voice_ready

SERVER = os.environ.get("VR_LIVEKIT_SERVER")
BACKEND = Path(__file__).resolve().parents[1]
LOUD = 1000

pytestmark = [
    pytest.mark.livekit,
    pytest.mark.skipif(not SERVER, reason="needs VR_LIVEKIT_SERVER"),
]


def tone(seconds: float) -> bytes:
    rate = protocol.SPOKEN_RATE
    samples = (int(9000 * math.sin(math.tau * 300 * n / rate)) for n in range(int(seconds * rate)))
    return array("h", samples).tobytes()


def loud(pcm: bytes) -> bool:
    return max(array("h", pcm), default=0) > LOUD


class Ears(SimulatedVoice):
    def __init__(self) -> None:
        self.seconds: list[float] = []

    async def hear(self, pcm: bytes) -> str:
        self.seconds.append(len(pcm) / (protocol.HEARD_RATE * protocol.SAMPLE_BYTES))
        return QUESTION if loud(pcm) else ""


@pytest.fixture
async def server(tmp_path):
    with (tmp_path / "livekit.txt").open("wb") as out:
        process = subprocess.Popen(
            [SERVER, "--dev", "--config", str(BACKEND / "livekit-local.yaml")],
            stdout=out,
            stderr=subprocess.STDOUT,
        )
        try:
            async with asyncio.timeout(20):
                while True:
                    assert process.poll() is None, "livekit-server stopped"
                    try:
                        _, writer = await asyncio.open_connection("127.0.0.1", 7880)
                        writer.close()
                        break
                    except OSError:
                        await asyncio.sleep(0.1)
            yield
        finally:
            process.terminate()
            process.wait(10)


class Member:
    """What a browser will do in Phase 5C."""

    def __init__(self) -> None:
        from livekit import rtc

        self.rtc, self.room = rtc, rtc.Room()
        self.source = rtc.AudioSource(protocol.SPOKEN_RATE, 1)
        self.told: list[dict] = []
        self.last_loud = 0.0
        self.tasks: list[asyncio.Task] = []

    async def join(self, opened: dict) -> None:
        rtc = self.rtc
        self.room.on("data_received", lambda packet: self.told.append(json.loads(packet.data)))
        self.room.on("track_subscribed", lambda track, *_: self._listen(track))
        await self.room.connect(opened["url"], opened["token"])
        track = rtc.LocalAudioTrack.create_audio_track("microphone", self.source)
        options = rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE)
        await self.room.local_participant.publish_track(track, options)

    def _listen(self, track) -> None:
        async def listen() -> None:
            stream = self.rtc.AudioStream(track, sample_rate=protocol.SPOKEN_RATE, num_channels=1)
            async for event in stream:
                if loud(bytes(event.frame.data)):
                    self.last_loud = time.monotonic()

        self.tasks.append(asyncio.create_task(listen()))

    def heard(self, kind: str) -> list[dict]:
        return [m for m in self.told if m["type"] == kind]

    async def signal(self, kind: str) -> None:
        data = json.dumps({"type": kind}).encode()
        await self.room.local_participant.publish_data(data, reliable=True, topic="voice")

    async def speak(self, seconds: float = 1.0) -> None:
        await self.signal("speech_start")
        pcm = tone(seconds)
        step = protocol.SPOKEN_RATE * protocol.SAMPLE_BYTES // 50
        for at in range(0, len(pcm), step):
            piece = pcm[at : at + step]
            samples = len(piece) // protocol.SAMPLE_BYTES
            frame = self.rtc.AudioFrame(piece, protocol.SPOKEN_RATE, 1, samples)
            await self.source.capture_frame(frame)
        await self.source.wait_for_playout()
        await self.signal("speech_end")

    async def leave(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.room.disconnect()
        await self.source.aclose()


async def test_a_conversation_over_livekit(site, app, settings, server, tmp_path):  # noqa: F811
    await voice_ready(site, (HOURS, "internal"))
    ears = Ears()
    site.services.voices = FixedVoices(ears)
    site.services.pipeline.answers = Scripted(TWO)
    member = Member()
    async with listening(app) as url:
        # Only what a worker needs: no database address, no master key.
        env = {k: v for k, v in os.environ.items() if not k.startswith("VR_")} | {
            "VR_VOICE_API_URL": url,
            "VR_VOICE_WORKER_SECRET": settings.voice_worker_secret.get_secret_value(),
        }
        log = tmp_path / "worker.txt"
        with log.open("wb") as out:
            worker = subprocess.Popen(
                [sys.executable, "-m", "app.voice.worker"],
                env=env,
                cwd=BACKEND,
                stdout=out,
                stderr=subprocess.STDOUT,
            )
        try:
            opened = await start(site)
            await member.join(opened)
            await until(lambda: member.heard("ready"), 30)

            # A whole answer
            await member.speak()
            await until(lambda: member.heard("done"), 30)
            assert member.last_loud > 0
            assert member.heard("heard")[0]["text"] == QUESTION
            assert [m["number"] for m in member.heard("say")] == [1, 2]
            first = (await saved_messages(site))[-1]
            assert "8:00" in first.text and "Parking" in first.text and not first.interrupted
            # The member spoke for one second. Little may be lost or added on the way.
            assert 0.9 < ears.seconds[0] < 2.0

            # Spoken over
            member.last_loud = 0.0
            await member.speak()
            await until(lambda: member.last_loud > 0, 20)
            cut_at = time.monotonic()
            await member.signal("speech_start")
            await until(lambda: member.heard("stopped"))
            await until(lambda: len(member.heard("done")) == 2)
            await asyncio.sleep(1.5)
            silent_after = member.last_loud - cut_at
            assert silent_after < 1
            last = (await saved_messages(site))[-1]
            assert last.role == "user" or (last.interrupted and "Parking" not in last.text)

            memory = psutil.Process(worker.pid)
            used = sum(p.memory_info().rss for p in (memory, *memory.children(recursive=True)))
            print(
                f"\nquestion heard as {ears.seconds[0]:.2f} s; silent {silent_after * 1000:.0f} ms"
                f" after the interruption; worker {used // 2**20} MB"
            )

            # Leaving ends the session.
            await member.leave()
            await no_rows(site)
            # Written after the worker has left the room, which is after the row is gone.
            await until(lambda: "Voice session over" in log.read_text("utf-8", "replace"))
        finally:
            worker.terminate()
            worker.wait(10)
    text = log.read_text(encoding="utf-8", errors="replace")
    assert "Voice session over" in text and "failed" not in text
    assert not samples.says(text, "8:00")
    for private in ("Northwind", "Parking", opened["token"], "eyJ", "Bearer"):
        assert private not in text
    # Only the two programs' own logs were written, and they are small: no sound.
    assert {p.name for p in tmp_path.glob("*.txt")} == {"worker.txt", "livekit.txt"}
    assert log.stat().st_size < 20_000
