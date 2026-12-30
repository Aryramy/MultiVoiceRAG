"""Streamed answers from each provider, and the streaming client's limits. No real provider."""

import json

import httpx
import pytest

from app.core.safe_http import SafeClient, UnsafeEndpoint
from app.db.models import Provider
from app.providers import ProviderError, chat
from app.providers.gate import new_key_permit
from tests.test_vision import KEY, PUBLIC, workspace

CHAT_URL = "https://models.example.com/v1"


def sse(*events: dict | str) -> bytes:
    lines = []
    for event in events:
        data = event if isinstance(event, str) else json.dumps(event)
        lines.append(f"data: {data}\n\n")
    return ": keep-alive\n\n".join(lines).encode()


class FakeChat:
    """Streams answers the way each provider does. `refuse` names settings to turn down."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.refuse: set[str] = set()
        self.status: int | None = None
        self.pieces = ["The clinic opens ", "at 8:00 [1]."]
        self.finish: str | None = None
        self.headers: dict[str, str] = {}

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        body = json.loads(request.content)
        if self.status:
            message = json.dumps({"error": {"message": f"bad {KEY}"}}).encode()
            return httpx.Response(self.status, stream=httpx.ByteStream(message))
        sent = {**body, **body.get("generationConfig", {})}
        for setting in self.refuse:
            if setting in sent:
                message = f"Unsupported parameter: '{setting}' is not supported with this model."
                text = json.dumps({"error": {"message": message}}).encode()
                return httpx.Response(400, stream=httpx.ByteStream(text))
        if request.headers["host"] == "generativelanguage.googleapis.com":
            events = [{"candidates": [{"content": {"parts": [{"text": "x", "thought": True}]}}]}]
            events += [{"candidates": [{"content": {"parts": [{"text": p}]}}]} for p in self.pieces]
            events.append({"candidates": [{"finishReason": self.finish or "STOP"}]})
            stream = sse(*events)
        else:
            events = [{"choices": [{"delta": {"content": p}}]} for p in self.pieces]
            events.append({"choices": [{"delta": {}, "finish_reason": self.finish or "stop"}]})
            events.append({"choices": [], "usage": {"total_tokens": 9}})
            stream = sse(*events, "[DONE]")
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream", **self.headers},
            stream=httpx.ByteStream(stream),
        )


@pytest.fixture
def fake():
    chat.forget_learned()
    yield FakeChat()
    chat.forget_learned()


def client(fake: FakeChat, max_bytes: int | None = None) -> SafeClient:
    async def resolver(host, port):
        return [PUBLIC]

    made = SafeClient(resolver=resolver, transport=httpx.MockTransport(fake.handle))
    if max_bytes is not None:
        made._max_bytes = max_bytes
    return made


def task(model: str) -> chat.ChatTask:
    return chat.ChatTask(
        model=model,
        system="system",
        user="question",
        max_output_tokens=700,
        seconds=5,
        idle_seconds=5,
    )


async def written(fake, provider, model, endpoint=None, max_bytes=None) -> str:
    permit = new_key_permit(workspace(), provider, KEY, endpoint)
    pieces = [p async for p in chat.stream_text(client(fake, max_bytes), permit, task(model))]
    return "".join(pieces)


@pytest.mark.parametrize(
    ("provider", "model", "endpoint", "path"),
    [
        (Provider.OPENAI, "gpt-4.1-x", None, "/v1/chat/completions"),
        (Provider.OPENROUTER, "vendor/model-x", None, "/api/v1/chat/completions"),
        (Provider.COMPATIBLE, "local-model", CHAT_URL, "/v1/chat/completions"),
        (Provider.GEMINI, "gemini-2.5-flash", None, "/v1beta/models/gemini-2.5-flash"),
    ],
)
async def test_each_provider_streams_the_answer(fake, provider, model, endpoint, path):
    assert await written(fake, provider, model, endpoint) == "The clinic opens at 8:00 [1]."
    request = fake.requests[0]
    assert request.url.path.startswith(path)
    body = json.loads(request.content)
    assert "tools" not in body
    if provider is Provider.GEMINI:
        assert request.url.params["alt"] == "sse"
        assert request.headers["x-goog-api-key"] == KEY
        assert body["generationConfig"]["temperature"] == 0
        assert body["systemInstruction"]["parts"][0]["text"] == "system"
    else:
        assert body["stream"] is True
        assert request.headers["authorization"] == f"Bearer {KEY}"
        assert body["messages"][0] == {"role": "system", "content": "system"}
    if provider is Provider.OPENAI:
        assert body["store"] is False
    if provider is Provider.OPENROUTER:
        assert body["provider"]["data_collection"] == "deny"
    assert request.headers["accept-encoding"] == "identity"


async def test_reasoning_models_get_low_effort_and_room_to_think(fake):
    await written(fake, Provider.OPENAI, "o4-mini")
    body = json.loads(fake.requests[0].content)
    assert body["reasoning_effort"] == "low" and "temperature" not in body
    assert body["max_completion_tokens"] >= chat.REASONING_OUTPUT_TOKENS


async def test_a_self_hosted_model_is_told_not_to_think(fake):
    """Its thinking counted towards the output limit, so the answer came back empty."""
    await written(fake, Provider.COMPATIBLE, "local-model", CHAT_URL)
    body = json.loads(fake.requests[0].content)
    assert body["reasoning_effort"] == "none" and body["temperature"] == 0


async def test_a_self_hosted_server_without_that_setting_still_answers(fake):
    fake.refuse = {"reasoning_effort"}
    assert await written(fake, Provider.COMPATIBLE, "local-model", CHAT_URL)
    body = json.loads(fake.requests[-1].content)
    assert "reasoning_effort" not in body
    # It may think all the same, and that counts in the limit: the answer was cut off.
    assert body["max_tokens"] >= chat.REASONING_OUTPUT_TOKENS


async def test_a_refused_setting_is_retried_once_and_remembered(fake):
    fake.refuse = {"temperature"}
    assert await written(fake, Provider.COMPATIBLE, "local-model", CHAT_URL)
    assert len(fake.requests) == 2
    assert "temperature" not in json.loads(fake.requests[1].content)
    await written(fake, Provider.COMPATIBLE, "local-model", CHAT_URL)
    assert len(fake.requests) == 3


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (400, "model_refused"),
        (401, "key_rejected"),
        (402, "provider_no_credit"),
        (404, "model_unavailable"),
        (429, "provider_rate_limited"),
        (500, "provider_error"),
    ],
)
async def test_errors_become_our_codes_and_never_repeat_the_key(fake, status, code, caplog):
    fake.status = status
    with pytest.raises(ProviderError) as caught:
        await written(fake, Provider.OPENAI, "gpt-4.1-x")
    assert caught.value.code == code
    assert KEY not in str(caught.value) and KEY not in repr(caught.value)
    assert f"openai 'gpt-4.1-x' status={status} code={code} said: bad …" in caplog.text
    assert KEY not in caplog.text


async def test_a_404_of_openrouter_names_the_privacy_rule(fake):
    fake.status = 404
    with pytest.raises(ProviderError) as caught:
        await written(fake, Provider.OPENROUTER, "vendor/model-x")
    assert caught.value.code == "provider_no_private_host"


@pytest.mark.parametrize(
    ("error", "code"),
    [
        ({"code": 402, "message": KEY}, "provider_no_credit"),
        ({"code": 429, "message": KEY}, "provider_rate_limited"),
        ({"code": "server_error", "message": KEY}, "provider_error"),
        ("broken", "provider_error"),
    ],
)
@pytest.mark.parametrize("provider", [Provider.OPENROUTER, Provider.GEMINI])
async def test_an_error_inside_the_stream_keeps_its_meaning(provider, error, code):
    class Breaks(FakeChat):
        def handle(self, request):
            return httpx.Response(200, stream=httpx.ByteStream(sse({"error": error})))

    with pytest.raises(ProviderError) as caught:
        await written(Breaks(), provider, "gemini-2.5-flash")
    assert caught.value.code == code and KEY not in repr(caught.value)


@pytest.mark.parametrize(
    ("provider", "finish"),
    [(Provider.OPENAI, "content_filter"), (Provider.GEMINI, "SAFETY")],
)
async def test_a_blocked_answer_is_an_error(fake, provider, finish):
    fake.finish = finish
    model = "gemini-2.5-flash" if provider is Provider.GEMINI else "gpt-4.1-x"
    with pytest.raises(ProviderError) as caught:
        await written(fake, provider, model)
    assert caught.value.code == "provider_refused"


async def test_a_stream_that_never_finishes_is_an_error(fake):
    class Cut(FakeChat):
        def handle(self, request):
            stream = sse({"choices": [{"delta": {"content": "The clinic"}}]})
            return httpx.Response(200, stream=httpx.ByteStream(stream))

    with pytest.raises(ProviderError) as caught:
        await written(Cut(), Provider.OPENAI, "gpt-4.1-x")
    assert caught.value.code == "provider_error"


async def test_the_size_limit_holds_while_streaming(fake):
    fake.pieces = ["word " * 200] * 50
    with pytest.raises(ProviderError) as caught:
        await written(fake, Provider.OPENAI, "gpt-4.1-x", max_bytes=10_000)
    assert caught.value.code == "provider_unreachable"


async def test_compressed_or_redirected_answers_are_refused(fake):
    fake.headers = {"content-encoding": "gzip"}
    with pytest.raises(ProviderError):
        await written(fake, Provider.OPENAI, "gpt-4.1-x")

    class Moved(FakeChat):
        def handle(self, request):
            return httpx.Response(302, headers={"location": "https://169.254.169.254/"})

    with pytest.raises(ProviderError) as caught:
        await written(Moved(), Provider.OPENAI, "gpt-4.1-x")
    assert caught.value.code == "endpoint_redirect"


async def test_private_addresses_are_refused_before_connecting(fake):
    async def resolver(host, port):
        return ["10.0.0.5"]

    safe = SafeClient(resolver=resolver, transport=httpx.MockTransport(fake.handle))
    with pytest.raises(UnsafeEndpoint):
        async with safe.stream_post(
            CHAT_URL, {}, b"{}", seconds=5, idle_seconds=5
        ) as reply:  # pragma: no cover
            assert reply
    assert fake.requests == []
