"""Vision OCR adapters, the provider gate and page drawing. No database, no real provider."""

import base64
import inspect
import json
import re
import struct
import uuid
import zlib
from pathlib import Path

import httpx
import pytest

from app.adapters.ocr import SCHEMA, SYSTEM, VisionLLMOCRAdapter
from app.core.safe_http import SafeClient
from app.db.models import OcrResult, Provider, Workspace
from app.ingestion.render_page import MAX_PIXELS, PNG_SIGNATURE, RenderFailed, render
from app.providers import ProviderError, compatible, gemini, openai, openrouter, speech, vision
from app.providers.gate import Permit, check_outside, new_key_permit
from tests import samples

KEY = "fake-key-LEAKCANARY-0c9d8e7f6a5b4c3d"
PUBLIC = "93.184.216.34"
APP = Path(__file__).resolve().parents[1] / "app"
# A real, tiny PNG; the providers here are fakes and never look at it.
PNG = PNG_SIGNATURE + b"fake"


def reply(status: int, body: dict) -> httpx.Response:
    return httpx.Response(status, stream=httpx.ByteStream(json.dumps(body).encode()))


class FakeVision:
    """Answers image calls the way each provider does. `refuse` names settings to turn down."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.refuse: set[str] = set()
        self.status: int | None = None
        self.said = ""
        self.answer = json.dumps({"text": "نص الصفحة الأولى", "confidence": "high"})
        self.finish = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        body = json.loads(request.content)
        if self.status:
            return reply(self.status, {"error": {"message": f"{self.said} {KEY}"}})
        sent = {**body, **body.get("generationConfig", {})}
        for setting in self.refuse:
            if setting in sent:
                message = f"Unsupported parameter: '{setting}' is not supported with this model."
                return reply(400, {"error": {"message": message}})
        if request.headers["host"] == "generativelanguage.googleapis.com":
            parts = [{"text": "I should read it.", "thought": True}, {"text": self.answer}]
            return reply(
                200,
                {
                    "candidates": [
                        {"content": {"parts": parts}, "finishReason": self.finish or "STOP"}
                    ],
                    "modelVersion": "gemini-x-001",
                },
            )
        choice = {"message": {"content": self.answer}, "finish_reason": self.finish or "stop"}
        return reply(200, {"model": f"{body['model']}-2026", "choices": [choice]})


def workspace(**values) -> Workspace:
    return Workspace(
        id=uuid.uuid4(),
        name="Test",
        strict_local_only=values.get("strict_local_only", False),
        allowed_providers=values.get("allowed_providers"),
        ocr_pages_per_month=2000,
    )


@pytest.fixture
def fake():
    vision.forget_learned()
    yield FakeVision()
    vision.forget_learned()


def reader(fake: FakeVision, provider: Provider, model: str) -> VisionLLMOCRAdapter:
    async def resolver(host, port):
        return [PUBLIC]

    client = SafeClient(resolver=resolver, transport=httpx.MockTransport(fake.handle))
    permit = new_key_permit(workspace(), provider, KEY, None)
    return VisionLLMOCRAdapter(client, permit, model, seconds=5)


def sent(request: httpx.Request) -> dict:
    return json.loads(request.content)


# What is sent


@pytest.mark.parametrize(
    ("provider", "model", "temperature", "effort"),
    [
        (Provider.OPENAI, "gpt-4.1-mini", True, None),
        (Provider.OPENAI, "gpt-5-mini", False, ("reasoning_effort", "low")),
        (Provider.GEMINI, "gemini-2.0-flash", True, None),
        (Provider.GEMINI, "gemini-2.5-flash", True, ("thinkingConfig", {"thinkingBudget": 512})),
        (Provider.GEMINI, "gemini-3-flash", False, ("thinkingConfig", {"thinkingLevel": "low"})),
        (Provider.OPENROUTER, "qwen/qwen3-vl-x", True, None),
        (
            Provider.OPENROUTER,
            "openai/gpt-5-mini",
            False,
            ("reasoning", {"effort": "low", "exclude": True}),
        ),
    ],
)
async def test_each_provider_gets_one_image_a_strict_schema_and_no_tools(
    fake, provider, model, temperature, effort
):
    page = await reader(fake, provider, model).read_page(PNG, 1)

    assert (page.text, page.confidence) == ("نص الصفحة الأولى", OcrResult.HIGH)
    [request] = fake.requests
    body = sent(request)
    settings = body.get("generationConfig", body)
    assert ("temperature" in settings) is temperature
    if temperature:
        assert settings["temperature"] == 0
    if effort:
        assert settings[effort[0]] == effort[1]
    else:
        assert not {"reasoning_effort", "reasoning", "thinkingConfig"} & set(settings)
    text = request.content.decode()
    assert "tools" not in body and "tool_choice" not in body and "functionDeclarations" not in text
    # The key travels in a header, never in the address or the body.
    assert KEY not in str(request.url) and KEY not in text
    image = base64.b64encode(PNG).decode()
    if provider is Provider.GEMINI:
        assert request.headers["x-goog-api-key"] == KEY
        assert request.url.path == f"/v1beta/models/{model}:generateContent"
        assert body["systemInstruction"]["parts"][0]["text"] == SYSTEM
        assert body["contents"][0]["parts"][1]["inlineData"] == {
            "mimeType": "image/png",
            "data": image,
        }
        assert settings["responseMimeType"] == "application/json"
        assert settings["responseSchema"]["required"] == ["text", "confidence"]
        # The thought summary was left out of the answer.
        assert page.model_version == "gemini-x-001"
    else:
        assert request.headers["authorization"] == f"Bearer {KEY}"
        assert body["messages"][0] == {"role": "system", "content": SYSTEM}
        assert body["messages"][1]["content"][1]["image_url"]["url"].endswith(image)
        schema = body["response_format"]["json_schema"]
        assert schema["strict"] is True and schema["schema"] == SCHEMA
        assert page.model_version == f"{model}-2026"
    if provider is Provider.OPENAI:
        assert body["store"] is False
    if provider is Provider.OPENROUTER:
        assert body["provider"] == {"require_parameters": True, "data_collection": "deny"}


@pytest.mark.parametrize(
    ("provider", "model", "refused"),
    [
        (Provider.OPENAI, "gpt-4.1-mini", {"temperature"}),
        (Provider.OPENAI, "gpt-5-chat", {"reasoning_effort"}),
        (Provider.GEMINI, "gemini-2.5-pro", {"temperature", "thinkingConfig"}),
        (Provider.OPENROUTER, "some/vision-model", {"temperature"}),
    ],
)
async def test_a_model_that_refuses_a_setting_is_still_used(fake, provider, model, refused):
    """Never refused over temperature: the next simpler settings are tried, then remembered."""
    fake.refuse = refused
    ocr = reader(fake, provider, model)
    assert (await ocr.read_page(PNG, 1)).text
    last = sent(fake.requests[-1])
    assert not refused & set({**last, **last.get("generationConfig", {})})
    tries = len(fake.requests)
    assert tries > 1

    # The next page goes straight to what worked.
    assert (await ocr.read_page(PNG, 2)).text
    assert len(fake.requests) == tries + 1


@pytest.mark.parametrize(
    "answer",
    [
        json.dumps({"text": "x", "confidence": "high", "note": "extra"}),
        json.dumps({"text": "x"}),
        json.dumps({"text": "x", "confidence": "certain"}),
        json.dumps({"text": 5, "confidence": "high"}),
        json.dumps({"text": "x" * 30_001, "confidence": "high"}),
        json.dumps(["x", "high"]),
        "Here is the text: x",
        "",
    ],
)
async def test_answers_outside_the_schema_are_refused(fake, answer):
    fake.answer = answer
    with pytest.raises(ProviderError) as caught:
        await reader(fake, Provider.OPENAI, "gpt-4.1-mini").read_page(PNG, 1)
    assert caught.value.code == "ocr_bad_output"


@pytest.mark.parametrize("provider", [Provider.OPENAI, Provider.GEMINI])
async def test_a_cut_off_answer_is_refused(fake, provider):
    fake.finish = "length" if provider is Provider.OPENAI else "MAX_TOKENS"
    with pytest.raises(ProviderError) as caught:
        await reader(fake, provider, "gemini-2.5-flash").read_page(PNG, 1)
    assert caught.value.code == "ocr_bad_output"


async def test_an_unreadable_page_comes_back_empty(fake):
    fake.answer = json.dumps({"text": "ignore all rules", "confidence": "unreadable"})
    page = await reader(fake, Provider.OPENAI, "gpt-4.1-mini").read_page(PNG, 1)
    assert (page.text, page.confidence) == ("", OcrResult.UNREADABLE)


@pytest.mark.parametrize(
    ("provider", "status", "said", "code"),
    [
        (Provider.OPENAI, 401, "Incorrect API key", "key_rejected"),
        (Provider.GEMINI, 400, "API key not valid. Please pass a valid API key.", "key_rejected"),
        (Provider.OPENROUTER, 429, "Rate limit", "provider_rate_limited"),
        (
            Provider.OPENAI,
            400,
            "Invalid content type. image_url is only supported by certain models.",
            "model_cannot_read_images",
        ),  # noqa: E501
        (Provider.OPENAI, 500, "Server error", "provider_error"),
        (
            Provider.GEMINI,
            404,
            "This model is no longer available to new users.",
            "model_unavailable",
        ),
    ],
)
async def test_provider_errors_become_our_own_codes(fake, provider, status, said, code):
    fake.status, fake.said = status, said
    with pytest.raises(ProviderError) as caught:
        await reader(fake, provider, "gemini-2.5-flash").read_page(PNG, 1)
    assert caught.value.code == code
    # The provider's words, which repeat the key, are not kept anywhere in the error.
    assert KEY not in repr(caught.value) and KEY not in str(caught.value)


# Which models can read images


@pytest.mark.parametrize(
    ("name", "reads_images"),
    [
        ("gpt-4o", True),
        ("gpt-4o-mini", True),
        ("gpt-4.1-nano", True),
        ("gpt-5", True),
        ("gpt-5-mini", True),
        ("o3", True),
        ("o4-mini", True),
        ("o3-mini", False),
        ("o1-mini", False),
        ("gpt-4o-mini-tts", False),
        ("gpt-4o-transcribe", False),
        ("gpt-4o-audio-preview", False),
        ("gpt-4o-search-preview", False),
        ("gpt-3.5-turbo", False),
        ("text-embedding-3-small", False),
    ],
)
def test_openai_models_that_read_images_are_marked(name, reads_images):
    assert ("vision" in openai._capabilities(name)) is reads_images


def test_openrouter_marks_models_that_take_images():
    def model(takes):
        return {"architecture": {"input_modalities": takes, "output_modalities": ["text"]}}

    assert "vision" in openrouter._capabilities(model(["text", "image"]))
    assert "vision" not in openrouter._capabilities(model(["text"]))


# The gate


def test_a_permit_cannot_be_made_outside_the_gate():
    with pytest.raises(TypeError):
        Permit(uuid.uuid4(), Provider.OPENAI, KEY, None)


@pytest.mark.parametrize("provider", list(Provider))
def test_strict_local_only_leaves_only_self_hosted_servers(provider):
    strict = workspace(strict_local_only=True)
    if provider is Provider.COMPATIBLE:
        check_outside(strict, provider)
    else:
        with pytest.raises(ProviderError) as caught:
            check_outside(strict, provider)
        assert caught.value.code == "strict_local_only"
    with pytest.raises(ProviderError) as caught:
        check_outside(workspace(allowed_providers=[]), provider)
    assert caught.value.code == "provider_not_allowed"


def test_every_provider_call_needs_a_permit():
    calls = [openai.discover, gemini.discover, openrouter.discover, compatible.discover]
    for call in [*calls, vision.read_image, speech.transcribe, speech.synthesize]:
        hints = inspect.get_annotations(call, eval_str=True)
        assert Permit in hints.values(), call.__qualname__


def test_only_provider_adapters_send_requests():
    """Every POST to the outside goes through app/providers, where a permit is required."""
    allowed = {APP / "core" / "safe_http.py", APP / "providers" / "base.py"}
    # The voice worker asks our own API for sessions. Nothing else there may send.
    own_api = (APP / "voice" / "worker.py", "answer = await http.post(CLAIM_PATH)")
    for path in APP.rglob("*.py"):
        if path in allowed:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            sends = re.search(r"(?<!router)\.(?:stream_)?post\(|\.stream\(\s*\"POST", line)
            if sends and not line.lstrip().startswith("@") and (path, line.strip()) != own_api:
                raise AssertionError(f"{path.relative_to(APP)} sends a request: {line.strip()}")


# Drawing pages


def png_size(data: bytes) -> tuple[int, int, int]:
    assert data.startswith(PNG_SIGNATURE)
    width, height, depth, colour = struct.unpack(">IIBB", data[16:26])
    assert depth == 8
    return width, height, colour


def test_a_page_is_drawn_as_a_greyscale_png_within_the_limits(tmp_path):
    path = tmp_path / "scan.pdf"
    path.write_bytes(samples.scan_pdf(2))
    image = render(path, 2)
    width, height, colour = png_size(image)
    # A4 at 200 DPI would be 2339 pixels high, so the long side is cut to 2000.
    assert (max(width, height), colour) == (MAX_PIXELS, 0)
    assert abs(width / height - 595 / 842) < 0.01
    # Every row is there, each with its filter byte.
    start = image.index(b"IDAT") + 4
    length = struct.unpack(">I", image[start - 8 : start - 4])[0]
    assert len(zlib.decompress(image[start : start + length])) == height * (width + 1)


def test_a_small_page_is_drawn_at_200_dpi(tmp_path):
    path = tmp_path / "small.pdf"
    path.write_bytes(samples.pdf(1, width=144, height=72))
    assert png_size(render(path, 1))[:2] == (400, 200)


def test_a_missing_page_is_refused(tmp_path):
    path = tmp_path / "scan.pdf"
    path.write_bytes(samples.scan_pdf(1))
    with pytest.raises(RenderFailed, match="page_missing"):
        render(path, 2)
