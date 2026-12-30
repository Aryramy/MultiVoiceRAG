"""Speech requests to each provider and what comes back. No real provider, no real speech."""

import base64
import json

import httpx
import pytest

from app.core.safe_http import SafeClient
from app.db.models import Provider
from app.providers import Capability, ProviderError, speech
from app.providers.base import error_words, refusal_code
from app.providers.gate import new_key_permit
from tests.test_vision import KEY, PUBLIC, workspace

ENDPOINT = "https://models.example.com/v1"
PCM = bytes(range(256)) * 40
SPOKEN = [b"\x01\x02\x03", b"\x04\x05\x06\x07\x08"]


class FakeSpeech:
    """Hears and speaks the way each provider does."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.status = 200
        self.text = "متى تفتح العيادة؟"
        self.content_type = "audio/pcm"
        self.ending: list[dict] = [
            {"event_type": "interaction.completed", "interaction": {"status": "completed"}}
        ]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return self.json(self.status, {"error": {"message": f"bad API key {KEY}"}})
        path = request.url.path
        if path.endswith("/audio/transcriptions"):
            return self.json(200, {"text": self.text})
        if path.endswith("/audio/speech"):
            return httpx.Response(
                200,
                headers={"content-type": self.content_type},
                stream=httpx.ByteStream(b"".join(SPOKEN)),
            )
        if "stream" not in json.loads(request.content):
            steps = [
                {"type": "thought", "content": [{"type": "text", "text": "hm"}]},
                {"type": "model_output", "content": [{"type": "text", "text": self.text}]},
            ]
            return self.json(200, {"status": "completed", "steps": steps})
        events = [
            {"event_type": "interaction.created"},
            *(
                {
                    "event_type": "step.delta",
                    "delta": {"type": "audio", "data": base64.b64encode(piece).decode()},
                }
                for piece in SPOKEN
            ),
            *self.ending,
        ]
        body = "".join(f"data: {json.dumps(e)}\n\n" for e in events).encode()
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=httpx.ByteStream(body)
        )

    @staticmethod
    def json(status: int, body: dict) -> httpx.Response:
        return httpx.Response(status, stream=httpx.ByteStream(json.dumps(body).encode()))


@pytest.fixture
def fake() -> FakeSpeech:
    return FakeSpeech()


def permit(provider: Provider):
    endpoint = ENDPOINT if provider is Provider.COMPATIBLE else None
    return new_key_permit(workspace(), provider, KEY, endpoint)


def client(fake: FakeSpeech) -> SafeClient:
    async def resolver(host, port):
        return [PUBLIC]

    return SafeClient(resolver=resolver, transport=httpx.MockTransport(fake.handle))


async def hear(fake, provider, model="hear-x") -> str:
    task = speech.HearTask(model, PCM, 5)
    return await speech.transcribe(client(fake), permit(provider), task)


async def speak(fake, provider, text="The clinic opens at 8:00.") -> list[bytes]:
    task = speech.SpeakTask("speak-x", "Nova", text, 5, 5)
    return [p async for p in speech.synthesize(client(fake), permit(provider), task)]


@pytest.mark.parametrize("provider", list(Provider))
async def test_each_provider_hears(fake, provider):
    assert await hear(fake, provider) == fake.text
    request = fake.requests[0]
    assert KEY not in str(request.url)
    recording = speech.wav(PCM)
    assert recording[:4] == b"RIFF" and recording.endswith(PCM)
    if provider in (Provider.OPENAI, Provider.COMPATIBLE):
        assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
        assert recording in request.content and b'name="model"\r\n\r\nhear-x' in request.content
        return
    body = json.loads(request.content)
    assert base64.b64encode(recording).decode() in json.dumps(body)
    if provider is Provider.GEMINI:
        # Google keeps these requests unless told not to.
        assert body["store"] is False
        assert request.headers["x-goog-api-key"] == KEY
    else:
        assert body["provider"]["data_collection"] == "deny"


@pytest.mark.parametrize("provider", [Provider.GEMINI, Provider.OPENROUTER, Provider.COMPATIBLE])
async def test_each_voice_speaks_the_text_unchanged_in_whole_samples(fake, provider):
    text = "The clinic opens at 8:00."
    pieces = await speak(fake, provider, text)
    assert b"".join(pieces) == b"".join(SPOKEN)
    assert all(len(piece) % 2 == 0 for piece in pieces)
    body = json.loads(fake.requests[0].content)
    if provider is Provider.GEMINI:
        assert body["input"][0]["content"] == [{"type": "text", "text": text}]
        assert body["store"] is False
    else:
        assert body["input"] == text and body["response_format"] == "pcm"
    if provider is Provider.OPENROUTER:
        assert body["output_delivery"] == "stream"
        assert body["provider"]["data_collection"] == "deny"


async def test_openai_has_no_voice(fake):
    with pytest.raises(ProviderError) as caught:
        await speak(fake, Provider.OPENAI)
    assert caught.value.code == "speech_not_available" and fake.requests == []
    assert not speech.usable(Provider.OPENAI, "gpt-x-tts", Capability.TTS)
    # A general Gemini model could answer the question instead of writing it down.
    assert not speech.usable(Provider.GEMINI, "gemini-x-flash", Capability.STT)
    assert speech.usable(Provider.GEMINI, "gemini-x-transcribe", Capability.STT)


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (400, "speech_refused"),
        (401, "key_rejected"),
        (402, "provider_no_credit"),
        (404, "provider_no_private_host"),
        (422, "speech_refused"),
        (429, "provider_rate_limited"),
        (500, "provider_error"),
    ],
)
async def test_errors_become_our_codes_and_never_repeat_the_key(fake, status, code, caplog):
    fake.status = status
    for call in (hear, speak):
        with pytest.raises(ProviderError) as caught:
            await call(fake, Provider.OPENROUTER)
        assert (caught.value.code, caught.value.status) == (code, status)
        assert KEY not in repr(caught.value)
    assert caplog.text.count(f"status={status} code={code}") == 2
    assert "openrouter 'speak-x' 'Nova'" in caplog.text and "bad API key …" in caplog.text
    assert KEY not in caplog.text


async def test_only_a_provider_that_is_told_to_keep_nothing_blames_that_for_a_404(fake):
    fake.status = 404
    with pytest.raises(ProviderError) as caught:
        await speak(fake, Provider.COMPATIBLE)
    assert caught.value.code == "speech_model_unavailable"


@pytest.mark.parametrize("provider", [Provider.OPENROUTER, Provider.COMPATIBLE])
async def test_without_a_voice_none_is_sent(fake, provider):
    for voice in ("Nova", None):
        task = speech.SpeakTask("speak-x", voice, "Hello.", 5, 5)
        assert [p async for p in speech.synthesize(client(fake), permit(provider), task)]
    named, unnamed = (json.loads(request.content) for request in fake.requests)
    assert named["voice"] == "Nova" and "voice" not in unnamed


# What the log may hold of a provider's error


def words(error, sent="", names=("speak-x", "Kore")) -> str:
    return error_words(json.dumps({"error": error}).encode(), KEY, names, sent)


def test_the_log_gets_the_reason_but_not_the_key_or_what_was_sent():
    sent = "The clinic opens at 8:00. تفتح العيادة"
    error = {
        "code": 400,
        "message": "Voice Kore not supported by speak-x; input was 'the CLINIC opens at 8:00', "
        + KEY,
        "metadata": {
            "provider_name": "Host",
            "raw": '{"error":"bad voice for تفتح, id req_8a7b6c5d"}',
        },
    }
    said = words(error, sent)
    assert said.startswith("400 Voice Kore not supported by speak-x input was …")
    assert "Host error bad voice for … id …" in said
    lowered = said.lower()
    for private in ("clinic", "opens", "8:00", "تفتح", "req_", "canary", KEY.lower()):
        assert private not in lowered, private


@pytest.mark.parametrize("piece", [KEY[:6], KEY[-4:], f"...{KEY[-5:]}", f"{KEY[:4]}***{KEY[-4:]}"])
def test_a_shortened_key_is_not_logged(piece):
    assert piece.strip(".") not in words({"message": f"Incorrect API key provided: {piece}"})


def test_parts_of_what_was_sent_are_not_logged_either():
    sent = "Patient Rahman owes 1250 dollars"
    said = words({"message": "bad input text=Rahm:owes and 1250 or rahman_owes here"}, sent)
    assert said == "bad input … and … or … here"


def test_for_sound_only_the_error_codes_are_logged():
    error = {"code": "invalid_audio", "type": "bad_request", "message": "heard: my secret"}
    assert words(error, sent=None) == "invalid_audio bad_request"


@pytest.mark.parametrize("body", [b"", b"<html>secret</html>", b"[]", b'{"error": 5}', b'"x"'])
def test_an_error_that_is_not_in_the_usual_form_logs_nothing(body):
    assert error_words(body, KEY) == "-"


def test_an_empty_account_is_not_called_too_many_requests():
    # As OpenAI reports it.
    assert refusal_code(429, '{"error": {"code": "insufficient_quota"}}') == "provider_no_credit"
    assert refusal_code(429, '{"error": {"code": "rate_limit"}}') == "provider_rate_limited"


async def test_a_voice_at_another_speed_is_refused(fake):
    fake.content_type = "audio/pcm;rate=16000"
    with pytest.raises(ProviderError) as caught:
        await speak(fake, Provider.COMPATIBLE)
    assert caught.value.code == "voice_not_supported"


@pytest.mark.parametrize(
    "ending",
    [
        [],
        [{"event_type": "error", "error": {"message": KEY}}],
        [{"event_type": "interaction.completed", "interaction": {"status": "failed"}}],
    ],
)
async def test_speech_that_breaks_off_is_an_error(fake, ending):
    fake.ending = ending
    with pytest.raises(ProviderError) as caught:
        await speak(fake, Provider.GEMINI)
    assert caught.value.code == "provider_error"


async def test_an_answer_that_is_not_a_transcript_is_an_error(fake):
    fake.text = None
    with pytest.raises(ProviderError) as caught:
        await hear(fake, Provider.OPENAI)
    assert caught.value.code == "provider_error"
