"""Text to speech on this server's own CPU, for every workspace. Chosen by VR_TTS_PROVIDER; without
it nothing here is loaded and each workspace's own speaking model is used.

It makes no outside call, so `strict_local_only` does not affect it and it needs no Permit. It never
downloads its model. The model's licence (OpenRAIL-M) is approved for local instances only, so the
hosted service refuses to start with it (D141).

The model gives 44.1 kHz and everything after it expects 24 kHz, so its sound is converted here.
Sound stays in memory. Logs hold times only.
"""

import asyncio
import logging
import math
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, Protocol

from app.core.config import Settings, TtsProvider
from app.providers.speech import SAMPLE_BYTES, SPOKEN_RATE
from app.voice.spoken_text import ARABIC, ENGLISH, Piece, pieces

log = logging.getLogger(__name__)

# Half a second. Sound goes out in small parts, as from a provider.
PART_BYTES = SPOKEN_RATE * SAMPLE_BYTES // 2
# The model puts about half a second of silence on each side, which would add up between the parts
# of a sentence. This much is kept, around anything louder than QUIET (of 1).
QUIET, SILENCE_BEFORE, SILENCE_AFTER = 0.01, 0.05, 0.25
# Of the low-pass filter: how many zero crossings on each side, and where it begins to cut.
CROSSINGS, ROLLOFF = 32, 0.95
# Signs the model has none for, where leaving them out would lose a pause.
SIGNS = str.maketrans({"؛": "،", "۔": "."})


class Engine(Protocol):
    """Blocking. `synthesize` gives mono samples from -1 to 1, and their rate."""

    def load(self) -> None: ...

    def synthesize(self, piece: Piece) -> tuple[Any, int]: ...


class SpeechModelMissing(RuntimeError):
    """The package or the model's files are not on this computer."""


class SupertonicEngine:
    def __init__(self, settings: Settings) -> None:
        self.folder: Path = (
            settings.supertonic_model_dir or settings.data_dir / "models" / "supertonic-3"
        )
        self.threads = settings.supertonic_threads
        self.steps, self.speed = settings.supertonic_steps, settings.supertonic_speed
        self.names = {ENGLISH: settings.supertonic_voice_en, ARABIC: settings.supertonic_voice_ar}
        self._model: Any = None
        self._voices: dict[str, Any] = {}

    def load(self) -> None:
        # Imported here: only an instance that uses it needs the package.
        try:
            from supertonic import TTS
            from supertonic.loader import has_all_onnx_modules
        except ImportError:
            raise SpeechModelMissing(
                "VR_TTS_PROVIDER=supertonic needs its package: see env.example"
            ) from None
        if not has_all_onnx_modules(self.folder):
            raise SpeechModelMissing(
                "VR_SUPERTONIC_MODEL_DIR does not hold the Supertonic model: see env.example"
            )
        model = TTS(model_dir=self.folder, auto_download=False, intra_op_num_threads=self.threads)
        for language, name in self.names.items():
            if name not in model.voice_style_names:
                raise SpeechModelMissing(
                    f"VR_SUPERTONIC_VOICE_{language.upper()} must be one of "
                    + ", ".join(sorted(model.voice_style_names))
                )
            self._voices[language] = model.get_voice_style(name)
        self._model = model
        # The first run is slow, so nobody has to wait for it.
        self.synthesize(Piece(ENGLISH, ENGLISH, "Hello."))

    def synthesize(self, piece: Piece) -> tuple[Any, int]:
        sound, _ = self._model.synthesize(
            self._known(piece.words),
            voice_style=self._voices[piece.voice],
            total_steps=self.steps,
            speed=self.speed,
            lang=piece.language,
        )
        return sound[0], self._model.sample_rate

    def _known(self, words: str) -> str:
        """The package refuses a whole sentence for one sign it does not know."""
        words = words.translate(SIGNS)
        known, unknown = self._model.model.text_processor.validate_text(words)
        return words if known else words.translate({ord(sign): " " for sign in unknown})


def trimmed(sound: Any, rate: int) -> Any:
    import numpy as np

    loud = np.flatnonzero(np.abs(sound) > QUIET)
    if not len(loud):
        return sound
    start = max(0, loud[0] - int(SILENCE_BEFORE * rate))
    return sound[start : loud[-1] + 1 + int(SILENCE_AFTER * rate)]


def resample(sound: Any, rate: int, target: int) -> Any:
    """The same sound at another rate: same length in seconds, same pitch. What the new rate cannot
    hold is filtered out first, or it would come back as noise."""
    import numpy as np

    if rate == target or not len(sound):
        return sound
    shared = math.gcd(rate, target)
    up, down = target // shared, rate // shared
    cut = min(1.0, target / rate) * ROLLOFF
    reach = math.ceil(CROSSINGS / cut)
    padded = np.pad(np.asarray(sound, dtype=np.float32), (reach, reach + down))
    windows = np.lib.stride_tricks.sliding_window_view(padded, 2 * reach)
    total = math.ceil(len(sound) * up / down)
    result = np.zeros(total, dtype=np.float32)
    # Output samples come in `up` groups. In each, all lie equally far from an input sample, so
    # they share one filter.
    for group in range(min(up, total)):
        first, offset = divmod(group * down, up)
        # The window starts `reach - 1` samples before the input sample at or before this one.
        distance = np.arange(1 - reach, reach + 1) - offset / up
        filter_ = np.sinc(distance * cut) * np.cos(np.pi * distance / (2 * reach)) ** 2
        filter_ = (filter_ / filter_.sum()).astype(np.float32)
        count = len(range(group, total, up))
        rows = windows[first + 1 :: down][:count]
        result[group::up] = rows @ filter_
    return result


def pcm16(sound: Any) -> bytes:
    import numpy as np

    return (np.clip(sound, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


class LocalSpeaker:
    """One piece at a time, whoever asks, so that sessions do not fight over the CPU."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._turn = asyncio.Lock()

    async def load(self) -> None:
        started = time.monotonic()
        await self._alone(self.engine.load)
        log.info("Speech model loaded: ms=%d", (time.monotonic() - started) * 1000)

    async def speak(self, text: str) -> AsyncIterator[bytes]:
        """The text as 24 kHz audio. Closing this early leaves the remaining pieces unspoken."""
        for piece in pieces(text):
            pcm = await self._alone(self._pcm, piece)
            for start in range(0, len(pcm), PART_BYTES):
                yield pcm[start : start + PART_BYTES]

    def _pcm(self, piece: Piece) -> bytes:
        sound, rate = self.engine.synthesize(piece)
        return pcm16(resample(trimmed(sound, rate), rate, SPOKEN_RATE))

    async def _alone(self, work: Callable, *args: object) -> Any:
        """A thread cannot be stopped. When the listener interrupts, the caller is let go at once,
        and the next piece, of anyone, waits until the thread has really ended."""
        await self._turn.acquire()
        job = asyncio.ensure_future(asyncio.to_thread(work, *args))

        def ended(done: asyncio.Future) -> None:
            self._turn.release()
            if not done.cancelled():
                done.exception()  # Seen, in case the caller is gone.

        job.add_done_callback(ended)
        return await asyncio.shield(job)


def build_speaker(settings: Settings) -> LocalSpeaker | None:
    """None: each workspace's own speaking model."""
    match settings.tts_provider:
        case TtsProvider.WORKSPACE:
            return None
        case TtsProvider.SUPERTONIC:
            return LocalSpeaker(SupertonicEngine(settings))
