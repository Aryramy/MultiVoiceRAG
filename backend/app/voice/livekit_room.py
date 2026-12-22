"""The worker's place in a LiveKit room. The only file that uses the LiveKit library.

Install it with the `voice` extra. Only the voice worker needs it.
"""

import asyncio
import json
import logging

from livekit import rtc

from app.voice.protocol import HEARD_RATE, SAMPLE_BYTES, SPOKEN_RATE

log = logging.getLogger(__name__)

TOPIC = "voice"
# Sound waiting in LiveKit. Little, so an interruption leaves little to drop.
QUEUED_MS = 400


class LiveKitRoom:
    def __init__(self) -> None:
        self.on_audio = lambda pcm: None
        self.on_message = lambda message: None
        self.joined, self.left = asyncio.Event(), asyncio.Event()
        self._room = rtc.Room()
        self._source = rtc.AudioSource(SPOKEN_RATE, 1, queue_size_ms=QUEUED_MS)
        self._listening: set[asyncio.Task] = set()

    async def join(self, url: str, token: str) -> None:
        room = self._room
        room.on("participant_connected", lambda _: self.joined.set())
        # The room holds the member and this worker only, so whoever leaves is the member.
        room.on("participant_disconnected", lambda _: self.left.set())
        room.on("disconnected", lambda *_: self.left.set())
        room.on("track_subscribed", self._on_track)
        room.on("data_received", self._on_data)
        await room.connect(url, token)
        if room.remote_participants:
            self.joined.set()
        track = rtc.LocalAudioTrack.create_audio_track("answer", self._source)
        options = rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE)
        await room.local_participant.publish_track(track, options)

    def _on_track(self, track: rtc.Track, *_: object) -> None:
        if track.kind == rtc.TrackKind.KIND_AUDIO:
            task = asyncio.create_task(self._listen(track))
            self._listening.add(task)
            task.add_done_callback(self._listening.discard)

    async def _listen(self, track: rtc.Track) -> None:
        stream = rtc.AudioStream(track, sample_rate=HEARD_RATE, num_channels=1)
        try:
            async for event in stream:
                self.on_audio(bytes(event.frame.data))
        finally:
            await stream.aclose()

    def _on_data(self, packet: rtc.DataPacket) -> None:
        if packet.topic != TOPIC:
            return
        try:
            message = json.loads(packet.data)
        except ValueError:
            return
        if isinstance(message, dict):
            self.on_message(message)

    async def play(self, pcm: bytes) -> None:
        samples = len(pcm) // SAMPLE_BYTES
        frame = rtc.AudioFrame(pcm[: samples * SAMPLE_BYTES], SPOKEN_RATE, 1, samples)
        await self._source.capture_frame(frame)

    def queued_seconds(self) -> float:
        return self._source.queued_duration

    def silence(self) -> None:
        self._source.clear_queue()

    async def tell(self, message: dict) -> None:
        data = json.dumps(message, ensure_ascii=False).encode()
        await self._room.local_participant.publish_data(data, reliable=True, topic=TOPIC)

    async def leave(self) -> None:
        for task in list(self._listening):
            task.cancel()
        await asyncio.gather(*self._listening, return_exceptions=True)
        await self._room.disconnect()
        await self._source.aclose()
