"""Provider keys, adapters, allowed providers, rotation, and the leak scan."""

import base64
import json
import logging
import os
import uuid

import httpx
import pytest
from sqlalchemy import select

from app.cli import rotate_keys
from app.core.crypto import SecretBox, UnknownKeyVersion, build_box
from app.core.safe_http import SafeClient
from app.core.secrets_context import provider_key_context
from app.db.models import AuditLog, ProviderKey
from app.db.session import Scope
from app.providers.gemini import _capabilities

KEY = "fake-key-LEAKCANARY-7f3a9c1e5b2d8046"
PUBLIC = "93.184.216.34"


class FakeProviders:
    """The four providers as far as discovery goes. `mode` makes them misbehave."""

    def __init__(self) -> None:
        self.mode = "ok"
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        sent = str(request.headers)
        if self.mode == "echo_401":
            return self.json(401, {"error": f"Incorrect API key provided: {sent}"})
        if self.mode == "echo_402":
            return self.json(402, {"error": {"code": 402, "message": f"No credit: {sent}"}})
        if self.mode == "echo_500":
            return self.json(500, {"error": sent})
        if self.mode == "redirect":
            return httpx.Response(302, headers={"Location": f"https://evil.example/{KEY}"})
        if self.mode == "crash":
            raise RuntimeError(f"Illegal header value {sent}")
        if self.mode == "garbage":
            return httpx.Response(200, stream=httpx.ByteStream(f"<html>{sent}".encode()))
        path, host = request.url.path, request.headers["host"]
        if self.mode == "echo_names":
            return self.json(200, {"data": [{"id": f"gpt-{KEY}"}, {"id": "gpt-ok"}]})
        if host == "generativelanguage.googleapis.com":
            if "pageToken" not in request.url.params:
                return self.json(200, {"models": [gemini("gemini-x-flash")], "nextPageToken": "2"})
            names = ("gemini-x-flash-tts", "gemini-x-transcribe")
            return self.json(200, {"models": [gemini(name) for name in names]})
        if host == "openrouter.ai":
            if path.endswith("/key"):
                return self.json(200, {"data": {"label": KEY}})
            return self.json(
                200,
                {
                    "data": [
                        router("a/chat", ["text"], ["text"]),
                        router("a/speak", ["text"], ["speech"], ["Nova"]),
                        router("b/speak", ["text"], ["speech"], ["Tara", "Nova", f"x{KEY}", 5]),
                        router("c/speak", ["text"], ["speech"], None),
                        router("d/speak", ["text"], ["speech"], "unknown"),
                        router("a/hear", ["audio"], ["transcription"]),
                        router("a/draw", ["text"], ["image"]),
                    ]
                },
            )
        names = ["gpt-x", "gpt-x-transcribe", "gpt-x-tts", "text-embedding-x", "gpt-x-realtime"]
        return self.json(200, {"data": [{"id": name} for name in names]})

    @staticmethod
    def json(status: int, body: dict) -> httpx.Response:
        return httpx.Response(status, stream=httpx.ByteStream(json.dumps(body).encode()))


def gemini(name):
    return {"name": f"models/{name}", "supportedGenerationMethods": ["generateContent"]}


def router(name, takes, gives, voices=None):
    architecture = {"input_modalities": takes, "output_modalities": gives}
    return {"id": name, "architecture": architecture, "supported_voices": voices}


@pytest.fixture
def providers(app):
    fake = FakeProviders()

    async def resolver(host, port):
        return ["10.0.0.7"] if host.endswith(".internal") else [PUBLIC]

    app.state.services.http = SafeClient(
        resolver=resolver, transport=httpx.MockTransport(fake.handle)
    )
    return fake


@pytest.fixture
async def clinic(world, providers):
    operator = await world.operator()
    workspace_id, boss = await world.workspace(operator)
    return operator, workspace_id, boss


def url(workspace_id, provider="", action=""):
    return "/".join(p for p in (f"/api/workspaces/{workspace_id}/providers", provider, action) if p)


async def save(person, workspace_id, provider="openai", **body):
    return await person.http.put(url(workspace_id, provider), json={"api_key": KEY, **body})


async def stored(database, workspace_id) -> list[ProviderKey]:
    async with database.session(Scope(uuid.UUID(workspace_id))) as session:
        return list(await session.scalars(select(ProviderKey).order_by(ProviderKey.provider)))


@pytest.mark.parametrize(
    ("provider", "capabilities", "voice_count"),
    [
        ("openai", ["llm", "stt"], 0),
        ("gemini", ["llm", "stt", "tts", "vision"], 30),
        ("openrouter", ["llm", "stt", "tts"], 2),
        ("compatible", ["llm", "stt", "tts"], 0),
    ],
)
async def test_each_adapter_lists_models_and_voices(
    clinic, providers, provider, capabilities, voice_count
):
    _, workspace_id, boss = clinic
    extra = {"endpoint": "https://models.example.com/v1/"} if provider == "compatible" else {}
    answer = await save(boss, workspace_id, provider, **extra)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["capabilities"] == capabilities
    assert len(body["voices"]) == voice_count
    assert body["masked_key"] == "••••8046"
    assert not any("realtime" in m["id"] or "embed" in m["id"] for m in body["models"])
    # The key travels in a header, never in the address.
    assert all(KEY not in str(request.url) for request in providers.requests)


async def test_each_speaking_model_keeps_its_own_voices(clinic, providers, database):
    _, workspace_id, boss = clinic
    for provider in ("openrouter", "gemini"):
        assert (await save(boss, workspace_id, provider)).status_code == 200
    gemini_key, key = await stored(database, workspace_id)
    voices = {m["id"]: m["voices"] for m in key.models if "voices" in m}
    # Null, and anything that is no list: the provider does not know them.
    assert voices == {
        "a/speak": ["Nova"],
        "b/speak": ["Nova", "Tara"],
        "c/speak": [],
        "d/speak": [],
    }
    assert key.voices == ["Nova", "Tara"]
    assert [len(m["voices"]) for m in gemini_key.models if "voices" in m] == [30]


async def test_a_failed_check_says_what_an_admin_can_do(clinic, providers, caplog):
    caplog.set_level(logging.INFO)
    _, workspace_id, boss = clinic
    providers.mode = "echo_402"
    answer = await save(boss, workspace_id, "openrouter")
    assert (answer.status_code, answer.json()["detail"]) == (422, "provider_no_credit")
    assert "Provider check failed: openrouter status=402 provider_no_credit" in caplog.text


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("gemini-x-flash", {"llm", "vision"}),
        ("gemma-x-it", {"llm"}),
        ("gemini-x-transcribe", {"stt"}),
        ("gemini-x-flash-tts", {"tts"}),
        ("gemini-nano-banana-x", set()),
        ("lyria-x", set()),
        ("gemini-omni-x", set()),
        ("deep-research-x", set()),
        ("antigravity-x", set()),
        ("gemini-robotics-x", set()),
        ("gemini-x-computer-use", set()),
    ],
)
def test_gemini_models_are_sorted_by_purpose(name, expected):
    assert _capabilities(name, ["generateContent"]) == expected


async def test_features_need_all_three_for_voice(clinic, providers):
    _, workspace_id, boss = clinic
    empty = (await boss.http.get(url(workspace_id))).json()
    assert empty["keys"] == [] and not empty["features"]["chat"]
    await save(boss, workspace_id, "gemini")
    features = (await boss.http.get(url(workspace_id))).json()["features"]
    assert features == {"llm": True, "stt": True, "tts": True, "chat": True, "voice": True}


async def test_speech_we_cannot_use_is_hidden_in_lists_saved_earlier(clinic, providers, database):
    _, workspace_id, boss = clinic
    await save(boss, workspace_id, "openai")
    async with database.session(Scope(uuid.UUID(workspace_id))) as session:
        key = await session.scalar(select(ProviderKey))
        key.models = [{"id": "gpt-x-tts", "capabilities": ["tts"]}, *key.models]
        key.voices = ["alloy"]
        await session.commit()
    body = (await boss.http.get(url(workspace_id))).json()
    assert body["keys"][0]["voices"] == [] and body["features"]["tts"] is False
    assert "gpt-x-tts" not in [m["id"] for m in body["keys"][0]["models"]]


async def test_only_admins_reach_keys(world, clinic):
    _, workspace_id, boss = clinic
    await save(boss, workspace_id)
    other_id, other_boss = await world.workspace(clinic[0], "Other")
    for role in ("staff", "client"):
        person = await world.join(boss, workspace_id, role)
        assert (await person.http.get(url(workspace_id))).status_code == 403
        assert (await save(person, workspace_id)).status_code == 403
        assert (await person.http.delete(url(workspace_id, "openai"))).status_code == 403
    # Another workspace's admin, and the operator, learn nothing.
    for outsider in (other_boss, clinic[0]):
        assert (await outsider.http.get(url(workspace_id))).status_code == 404
        assert (await save(outsider, workspace_id)).status_code == 404
        test = await outsider.http.post(url(workspace_id, "openai", "test"))
        assert test.status_code == 404
    assert (await other_boss.http.get(url(other_id))).json()["keys"] == []


async def test_a_key_is_saved_only_if_it_works_and_replaced_in_place(clinic, providers, database):
    _, workspace_id, boss = clinic
    providers.mode = "echo_401"
    answer = await save(boss, workspace_id)
    assert answer.status_code == 422 and answer.json() == {"detail": "key_rejected"}
    assert await stored(database, workspace_id) == []

    providers.mode = "ok"
    await save(boss, workspace_id)
    first = (await stored(database, workspace_id))[0]
    assert KEY not in first.secret
    await save(boss, workspace_id)
    second = (await stored(database, workspace_id))[0]
    assert second.id == first.id and second.secret != first.secret

    providers.mode = "echo_500"
    test = await boss.http.post(url(workspace_id, "openai", "test"))
    assert test.status_code == 200 and test.json()["error"] == "provider_error"
    features = (await boss.http.get(url(workspace_id))).json()["features"]
    assert not features["chat"]

    assert (await boss.http.delete(url(workspace_id, "openai"))).status_code == 204
    assert await stored(database, workspace_id) == []


@pytest.mark.parametrize(
    ("endpoint", "code"),
    [
        (None, "endpoint_invalid"),
        ("http://models.example.com/v1", "endpoint_not_https"),
        ("https://user:pw@models.example.com/v1", "endpoint_invalid"),
        ("https://models.internal/v1", "endpoint_blocked"),
    ],
)
async def test_unsafe_endpoints_are_refused_by_the_api(clinic, providers, endpoint, code):
    _, workspace_id, boss = clinic
    answer = await save(boss, workspace_id, "compatible", endpoint=endpoint)
    assert answer.status_code == 422 and answer.json() == {"detail": code}
    assert providers.requests == []


async def test_a_new_address_needs_the_key_again(clinic, providers, database):
    _, workspace_id, boss = clinic
    await save(boss, workspace_id, "compatible", endpoint="https://a.example.com/v1")
    answer = await boss.http.put(
        url(workspace_id, "compatible"), json={"endpoint": "https://b.example.com/v1"}
    )
    assert answer.status_code == 422
    assert (await stored(database, workspace_id))[0].endpoint == "https://a.example.com/v1"
    openai = await save(boss, workspace_id, "openai", endpoint="https://b.example.com/v1")
    assert openai.json() == {"detail": "endpoint_invalid"}


async def test_the_operator_limits_providers(clinic, providers):
    operator, workspace_id, boss = clinic
    await save(boss, workspace_id, "openai")
    route = f"/api/operator/workspaces/{workspace_id}/providers"
    assert (await boss.http.put(route, json={"allowed": None})).status_code == 404
    assert (await operator.http.put(route, json={"allowed": ["gemini"]})).status_code == 204
    listed = (await operator.http.get("/api/operator/workspaces")).json()
    assert {"gemini"} == set(
        next(w for w in listed if w["id"] == workspace_id)["allowed_providers"]
    )

    calls = len(providers.requests)
    body = (await boss.http.get(url(workspace_id))).json()
    assert body["allowed"] == ["gemini"]
    assert body["keys"][0]["allowed"] is False and not body["features"]["chat"]
    for answer in (
        await save(boss, workspace_id, "openai"),
        await boss.http.post(url(workspace_id, "openai", "test")),
    ):
        assert answer.json() == {"detail": "provider_not_allowed"}
    assert len(providers.requests) == calls
    assert (await boss.http.delete(url(workspace_id, "openai"))).status_code == 204

    assert (await operator.http.put(route, json={"allowed": None})).status_code == 204
    assert len((await boss.http.get(url(workspace_id))).json()["allowed"]) == 4
    missing = f"/api/operator/workspaces/{uuid.uuid4()}/providers"
    assert (await operator.http.put(missing, json={"allowed": []})).status_code == 404


async def test_the_key_appears_nowhere(world, clinic, providers, database, caplog, capsys):
    """Scan every log, response, error, audit entry, email and stored row."""
    caplog.set_level(logging.DEBUG)
    operator, workspace_id, boss = clinic
    answers = []
    for mode in (
        "ok",
        "echo_401",
        "echo_402",
        "echo_500",
        "redirect",
        "crash",
        "garbage",
        "echo_names",
    ):
        providers.mode = mode
        answers.append(await save(boss, workspace_id))
        answers.append(await boss.http.post(url(workspace_id, "openai", "test")))
    providers.mode = "ok"
    answers.append(await save(boss, workspace_id, "openrouter"))
    answers.append(await boss.http.get(url(workspace_id)))
    answers.append(await operator.http.get("/api/operator/workspaces"))
    # Bad input that contains the key must not be repeated back.
    for body in ({"api_key": KEY + " é"}, {"api_key": [KEY]}, {"key": KEY}, {"api_key": KEY * 40}):
        answers.append(await boss.http.put(url(workspace_id, "openai"), json=body))
    answers.append(await boss.http.delete(url(workspace_id, "openai")))
    assert {a.status_code for a in answers} >= {200, 204, 422}

    async with database.session(Scope(uuid.UUID(workspace_id))) as session:
        audit = list(await session.scalars(select(AuditLog)))
        keys = list(await session.scalars(select(ProviderKey)))
    assert {"provider_key.saved", "provider_key.tested", "provider_key.removed"} <= {
        row.action for row in audit
    }
    output = capsys.readouterr()
    seen = [
        caplog.text,
        output.out,
        output.err,
        *(f"{a.headers} {a.text}" for a in answers),
        *(str(vars(row)) for row in [*audit, *keys]),
        *(f.read_text(encoding="utf-8") for f in (world.settings.data_dir / "outbox").iterdir()),
    ]
    assert "Provider check failed" in caplog.text
    # The canary's middle, so a shortened or cut copy is caught too.
    assert not [text for text in seen if "LEAKCANARY" in text]


async def test_rotation_keeps_existing_keys_working(
    clinic, providers, database, app, settings, world
):
    _, workspace_id, boss = clinic
    await save(boss, workspace_id)
    old_master = settings.master_key.get_secret_value()
    new_master = base64.b64encode(os.urandom(32)).decode()
    changed = settings.model_copy(
        update={
            "master_key": type(settings.master_key)(new_master),
            "master_key_version": 2,
            "previous_master_keys": {1: settings.master_key},
        }
    )
    app.state.services.box = build_box(changed)
    # Before rotating, old values are still readable.
    test = await boss.http.post(url(workspace_id, "openai", "test"))
    assert test.json()["error"] is None

    result = await rotate_keys(changed)
    # Other tests leave deliberately unreadable rows in the shared database.
    assert result.rotated >= 1
    assert (await rotate_keys(changed)).rotated == 0

    # The old master key can now be dropped.
    app.state.services.box = SecretBox(new_master, 2)
    row = (await stored(database, workspace_id))[0]
    assert row.key_version == 2 and row.secret.startswith("v2:")
    context = provider_key_context(row.workspace_id, row.id)
    assert app.state.services.box.decrypt(row.secret, context) == KEY
    with pytest.raises(UnknownKeyVersion):
        SecretBox(old_master).decrypt(row.secret, context)
    assert (await boss.http.post(url(workspace_id, "openai", "test"))).json()["error"] is None


async def test_rotation_reports_what_it_cannot_read(clinic, providers, settings):
    _, workspace_id, boss = clinic
    await save(boss, workspace_id)
    wrong = settings.model_copy(
        update={
            "master_key": type(settings.master_key)(base64.b64encode(os.urandom(32)).decode()),
            "master_key_version": 2,
        }
    )
    result = await rotate_keys(wrong)
    assert result.failed >= 1 and result.rotated == 0


# Strict local only, and the operator's other workspace settings


async def test_strict_local_only_blocks_every_outside_key_call(clinic, providers):
    operator, workspace_id, boss = clinic
    await save(boss, workspace_id, "openai")
    route = f"/api/operator/workspaces/{workspace_id}"
    assert (await boss.http.patch(route, json={"strict_local_only": True})).status_code == 404
    assert (await operator.http.patch(route, json={"strict_local_only": True})).status_code == 204
    listed = (await operator.http.get("/api/operator/workspaces")).json()
    assert next(w for w in listed if w["id"] == workspace_id)["strict_local_only"] is True

    calls = len(providers.requests)
    for answer in (
        await save(boss, workspace_id, "openai"),
        await save(boss, workspace_id, "gemini"),
        await boss.http.post(url(workspace_id, "openai", "test")),
    ):
        assert answer.status_code == 403
        assert answer.json() == {"detail": "strict_local_only"}
    assert len(providers.requests) == calls
    # A self-hosted server is still allowed.
    local = await save(boss, workspace_id, "compatible", endpoint="https://models.example.com/v1")
    assert local.status_code == 200, local.text
    assert len(providers.requests) > calls

    assert (await operator.http.patch(route, json={"strict_local_only": False})).status_code == 204
    assert (await save(boss, workspace_id, "openai")).status_code == 200


async def test_operator_changes_are_checked_and_audited(clinic, database):
    operator, workspace_id, boss = clinic
    route = f"/api/operator/workspaces/{workspace_id}"
    for wrong in ({"ocr_pages_per_month": -1}, {"ocr_pages_per_month": 10_000_000}):
        assert (await operator.http.patch(route, json=wrong)).status_code == 422
    missing = f"/api/operator/workspaces/{uuid.uuid4()}"
    assert (await operator.http.patch(missing, json={"strict_local_only": True})).status_code == 404
    changed = await operator.http.patch(
        route, json={"strict_local_only": True, "ocr_pages_per_month": 50}
    )
    assert changed.status_code == 204
    listed = (await operator.http.get("/api/operator/workspaces")).json()
    assert next(w for w in listed if w["id"] == workspace_id)["ocr_pages_per_month"] == 50
    async with database.session(Scope(uuid.UUID(workspace_id))) as session:
        actions = set(await session.scalars(select(AuditLog.action)))
    assert {"workspace.strict_local_only_on", "workspace.ocr_allowance"} <= actions


# The OCR model


def ocr_url(workspace_id):
    return f"/api/workspaces/{workspace_id}/ocr"


async def test_the_ocr_model_must_read_images_and_gemini_needs_a_paid_tier(
    world, clinic, providers, database
):
    operator, workspace_id, boss = clinic
    empty = (await boss.http.get(ocr_url(workspace_id))).json()
    assert (empty["provider"], empty["choices"], empty["month_cap"]) == (None, [], 2000)
    choose = {"provider": "gemini", "model": "gemini-x-flash"}
    assert (await boss.http.put(ocr_url(workspace_id), json=choose)).json() == {"detail": "no_key"}

    await save(boss, workspace_id, "gemini")
    await save(boss, workspace_id, "openai")
    choices = (await boss.http.get(ocr_url(workspace_id))).json()["choices"]
    # The fake OpenAI models read no images, so only Gemini is offered.
    assert choices == [{"provider": "gemini", "models": ["gemini-x-flash"]}]
    refused = {
        "compatible": (422, "ocr_not_available"),
        "openai": (422, "model_cannot_read_images"),
    }
    for provider, (status, code) in refused.items():
        answer = await boss.http.put(
            ocr_url(workspace_id), json={"provider": provider, "model": "gpt-x"}
        )
        assert (answer.status_code, answer.json()["detail"]) == (status, code)
    answer = await boss.http.put(ocr_url(workspace_id), json=choose)
    assert (answer.status_code, answer.json()["detail"]) == (422, "gemini_paid_tier_required")

    saved = await boss.http.put(ocr_url(workspace_id), json={**choose, "paid_tier_confirmed": True})
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert (body["provider"], body["model"], body["paid_tier_confirmed"]) == (
        "gemini",
        "gemini-x-flash",
        True,
    )
    async with database.session(Scope(uuid.UUID(workspace_id))) as session:
        actions = list(await session.scalars(select(AuditLog.action)))
    assert "ocr_settings.gemini_paid_tier_confirmed" in actions

    staff = await world.join(boss, workspace_id, "staff")
    assert (await staff.http.get(ocr_url(workspace_id))).status_code == 403
    assert (await operator.http.get(ocr_url(workspace_id))).status_code == 404

    await operator.http.patch(
        f"/api/operator/workspaces/{workspace_id}", json={"strict_local_only": True}
    )
    assert (await boss.http.get(ocr_url(workspace_id))).json()["choices"] == []
    blocked = await boss.http.put(
        ocr_url(workspace_id), json={**choose, "paid_tier_confirmed": True}
    )
    assert (blocked.status_code, blocked.json()["detail"]) == (403, "strict_local_only")
