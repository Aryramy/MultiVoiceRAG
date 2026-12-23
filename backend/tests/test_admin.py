"""Every route's access for every role, the audit log, usage, presets, limits and reviewed reports.
Runs on both databases. No provider is called."""

import asyncio
import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.adapters.verifier_models import VerifierThresholds
from app.api import activity
from app.db.models import AuditLog, Membership, Preset, UsageEvent
from app.db.session import Scope
from tests import samples
from tests.test_chat import HOURS, Doubting, Scripted, add_key, ask, ready, site  # noqa: F401
from tests.test_document_lifecycle import process, upload
from tests.test_providers import KEY, providers  # noqa: F401

QUESTION = "When does the Northwind clinic open on Sunday?"
WS = "/api/workspaces/{workspace_id}"
DOC = WS + "/documents/{document_id}"
VERSION = DOC + "/versions/{version_id}"

# Who may call what. A new route fails the test below until it is added here.
MEMBER = {
    ("get", WS),
    ("get", WS + "/preset"),
    ("get", DOC + "/file"),
    ("get", WS + "/chat/conversations"),
    ("get", WS + "/chat/conversations/{conversation_id}"),
    ("delete", WS + "/chat/conversations/{conversation_id}"),
    ("post", WS + "/chat/messages"),
    ("get", WS + "/chat/citations/{citation_id}"),
    ("post", WS + "/chat/messages/{message_id}/report"),
    ("post", WS + "/voice/sessions"),
    ("delete", WS + "/voice/sessions/{session_id}"),
}
ADMIN = {
    ("get", WS + "/members"),
    ("patch", WS + "/members/{membership_id}"),
    ("delete", WS + "/members/{membership_id}"),
    ("get", WS + "/invitations"),
    ("post", WS + "/invitations"),
    ("delete", WS + "/invitations/{invitation_id}"),
    ("get", WS + "/usage"),
    ("get", WS + "/audit"),
    ("put", WS + "/preset"),
    ("get", WS + "/providers"),
    ("put", WS + "/providers/{provider}"),
    ("delete", WS + "/providers/{provider}"),
    ("post", WS + "/providers/{provider}/test"),
    ("get", WS + "/documents"),
    ("post", WS + "/documents"),
    ("get", WS + "/documents/deletions"),
    ("get", DOC),
    ("delete", DOC),
    ("post", DOC + "/versions"),
    ("delete", VERSION),
    ("get", VERSION + "/ocr"),
    ("post", VERSION + "/ocr/approve"),
    ("post", VERSION + "/ocr/skip"),
    ("put", VERSION + "/file"),
    ("get", WS + "/ocr"),
    ("put", WS + "/ocr"),
    ("get", WS + "/chat/settings"),
    ("put", WS + "/chat/settings"),
    ("put", WS + "/chat/quotas/{membership_id}"),
    ("get", WS + "/chat/reports"),
    ("put", WS + "/chat/reports/{report_id}/review"),
    ("get", WS + "/voice/settings"),
    ("put", WS + "/voice/settings"),
}
OPERATOR = {
    ("get", "/api/operator/workspaces"),
    ("post", "/api/operator/workspaces"),
    ("patch", "/api/operator/workspaces/{workspace_id}"),
    ("put", "/api/operator/workspaces/{workspace_id}/providers"),
}
# Not about a workspace role: tested in test_auth.py and test_voice.py.
OTHER = {
    ("get", "/api/health"),
    ("post", "/api/auth/login"),
    ("post", "/api/auth/logout"),
    ("get", "/api/auth/me"),
    ("post", "/api/auth/two-step/setup"),
    ("post", "/api/auth/two-step/enable"),
    ("post", "/api/auth/two-step/verify"),
    ("post", "/api/auth/forgot-password"),
    ("post", "/api/auth/reset-password"),
    ("post", "/api/auth/invitation"),
    ("post", "/api/auth/invitation/accept"),
    ("post", "/api/voice-worker/claim"),
}


def admin_url(site) -> str:  # noqa: F811
    return f"/api/workspaces/{site.workspace_id}"


async def operator_sets(site, **limits) -> None:  # noqa: F811
    answer = await site.operator.http.patch(
        f"/api/operator/workspaces/{site.workspace_id}", json=limits
    )
    assert answer.status_code == 204, answer.text


# Access


async def test_every_route_checks_the_role(site, app):  # noqa: F811
    found = {(m, path) for path, methods in app.openapi()["paths"].items() for m in methods}
    assert found == MEMBER | ADMIN | OPERATOR | OTHER, "a route is missing from the lists above"

    boss, operator = site.boss, site.operator
    staff = await site.world.join(boss, site.workspace_id, "staff")
    client = await site.world.join(boss, site.workspace_id, "client")
    _, stranger = await site.world.workspace(operator, "Other")
    nobody = site.world.person()

    async def status(person, method, path):
        path = path.replace("{workspace_id}", site.workspace_id).replace("{provider}", "openai")
        path = re.sub(r"\{\w+\}", str(uuid.uuid4()), path)
        body = {} if method in ("post", "put", "patch") else None
        return (await person.http.request(method, path, json=body)).status_code

    for method, path in sorted(MEMBER | ADMIN | OPERATOR):
        for_operator, for_members = (method, path) in OPERATOR, (method, path) in MEMBER
        expected = {
            "nobody": (nobody, {401}),
            "stranger": (stranger, {404}),
            # The operator runs the platform and is not a member of its workspaces.
            "operator": (operator, None if for_operator else {404}),
            "client": (client, {404} if for_operator else None if for_members else {403}),
            "staff": (staff, {404} if for_operator else None if for_members else {403}),
            "admin": (boss, {404} if for_operator else None),
        }
        for name, (person, codes) in expected.items():
            got = await status(person, method, path)
            if codes is None:
                assert got not in (401, 403) and got < 500, (name, method, path, got)
            else:
                assert got in codes, (name, method, path, got)


# Audit


async def whole_log(site) -> list[dict]:  # noqa: F811
    entries, before = [], None
    while True:
        params = {"before": before} if before else {}
        answer = await site.boss.http.get(f"{admin_url(site)}/audit", params=params)
        assert answer.status_code == 200, answer.text
        page = answer.json()
        entries += page["entries"]
        before = page["next"]
        if before is None:
            return entries


async def test_every_change_is_in_the_log_without_secrets(site, providers):  # noqa: F811
    boss, base = site.boss, admin_url(site)

    async def do(method, path, body=None, person=boss, code=None):
        answer = await person.http.request(method, path, json=body)
        assert answer.status_code == code if code else answer.status_code < 300, answer.text
        return answer.json() if answer.content else None

    # Keys and models
    for body in ({"api_key": KEY}, {"api_key": KEY}):
        await do("PUT", f"{base}/providers/gemini", body)
    await do("POST", f"{base}/providers/gemini/test")
    paid = {"provider": "gemini", "model": "gemini-x-flash", "paid_tier_confirmed": True}
    await do("PUT", f"{base}/ocr", paid)
    await do("PUT", f"{base}/chat/settings", paid)
    voice = (await boss.http.get(f"{base}/voice/settings")).json()["choices"][0]
    await do(
        "PUT",
        f"{base}/voice/settings",
        {
            "stt_provider": "gemini",
            "stt_model": voice["stt_models"][0],
            "tts_provider": "gemini",
            "tts_model": voice["tts_models"][0],
            "tts_voice": voice["voices"][0],
            "paid_tier_confirmed": True,
        },
    )
    # The preset
    secret_text = "WELCOMECANARY"
    texts = {"welcome_en": secret_text, "welcome_ar": secret_text}
    await do("PUT", f"{base}/preset", {**texts, "strict": True})
    await do("PUT", f"{base}/preset", {**texts, "strict": False})
    # People
    staff = await site.world.join(boss, site.workspace_id, "staff")
    members = (await boss.http.get(f"{base}/members")).json()
    theirs = next(m["id"] for m in members if m["email"] == staff.email)
    for role in ("admin", "client", "staff"):
        await do("PATCH", f"{base}/members/{theirs}", {"role": role})
    await do("PUT", f"{base}/chat/quotas/{theirs}", {"daily_question_quota": 5})
    invited = await do(
        "POST", f"{base}/invitations", {"email": "late@example.com", "role": "client"}
    )
    await do("DELETE", f"{base}/invitations/{invited['id']}")
    # Documents
    ids = await upload(boss, site.workspace_id, "hours.txt", HOURS.encode())
    await process(site)
    again = await upload(
        boss, site.workspace_id, "b.txt", HOURS.encode(), document_id=ids["document_id"]
    )
    document = f"{base}/documents/{ids['document_id']}"
    await do("DELETE", f"{document}/versions/{again['version_id']}")
    made = await do(
        "POST",
        f"{base}/documents",
        {"file_name": "bad.pdf", "visibility": "public", "no_patient_data": True},
    )
    bad = await boss.http.put(
        f"{base}/documents/{made['document_id']}/versions/{made['version_id']}/file",
        content=b"not a pdf",
    )
    assert bad.status_code >= 400
    for seed, end in ((1, "approve"), (2, "skip")):
        scan = await upload(boss, site.workspace_id, "scan.pdf", samples.scan_pdf(1, seed=seed))
        await process(site)
        url = f"{base}/documents/{scan['document_id']}/versions/{scan['version_id']}/ocr"
        await do("POST", f"{url}/{end}", {"expected_pages": 1} if end == "approve" else None)
    # A report
    site.services.pipeline.answers = Scripted(["The clinic opens at 8:00 on Sunday [1]."])
    reply = await ask(staff, site, QUESTION)
    await do("POST", f"{site.base}/messages/{reply.message}/report", {"reason": "wrong"}, staff)
    report = (await boss.http.get(f"{site.base}/reports")).json()[0]["id"]
    for reviewed in (True, False):
        await do("PUT", f"{site.base}/reports/{report}/review", {"reviewed": reviewed})
    await do("DELETE", document)
    await do("DELETE", f"{base}/members/{theirs}")
    await do("DELETE", f"{base}/providers/gemini")
    # The operator
    await operator_sets(site, strict_local_only=True, page_limit=500, member_limit=9)
    await operator_sets(site, strict_local_only=False, ocr_pages_per_month=5)
    before = len(await whole_log(site))
    # Saying the same again changes nothing, so it is not logged.
    await operator_sets(site, strict_local_only=False, ocr_pages_per_month=5, page_limit=500)
    assert len(await whole_log(site)) == before
    allowed = f"/api/operator/workspaces/{site.workspace_id}/providers"
    await do("PUT", allowed, {"allowed": ["gemini"]}, site.operator)

    log = await whole_log(site)
    missing = set(ACTIONS) - {e["action"] for e in log}
    assert missing == set()
    text = str(log)
    assert "LEAKCANARY" not in text and secret_text not in text and "8:00" not in text
    assert site.operator.email not in text

    def entry(action):
        return next(e for e in log if e["action"] == action)

    assert entry("workspace.page_limit")["actor"] == "operator"
    assert entry("preset.saved")["actor_email"] == boss.email
    assert entry("member.removed")["target"] == staff.email
    assert entry("answer.reported")["actor"] == "former_member"
    assert entry("document.uploaded")["target"] == "scan.pdf"
    assert entry("invitation.accepted")["target"] == staff.email


# Every action the app writes. test_screen_texts.py checks this list against the source, and that
# each has a text in both languages.
ACTIONS = [
    "answer.report_reopened",
    "answer.report_reviewed",
    "answer.reported",
    "chat_settings.gemini_paid_tier_confirmed",
    "chat_settings.saved",
    "document.deleted",
    "document.no_patient_data_confirmed",
    "document.ocr_approved",
    "document.ocr_declined",
    "document.rejected",
    "document.replacement_reserved",
    "document.upload_reserved",
    "document.uploaded",
    "document.version_deleted",
    "invitation.accepted",
    "invitation.cancelled",
    "invitation.created",
    "member.quota_changed",
    "member.removed",
    "member.role.admin",
    "member.role.client",
    "member.role.staff",
    "ocr_settings.gemini_paid_tier_confirmed",
    "ocr_settings.saved",
    "preset.saved",
    "preset.strict_off",
    "preset.strict_on",
    "provider_key.removed",
    "provider_key.replaced",
    "provider_key.saved",
    "provider_key.tested",
    "voice_settings.gemini_paid_tier_confirmed",
    "voice_settings.saved",
    "workspace.created",
    "workspace.member_limit",
    "workspace.ocr_allowance",
    "workspace.page_limit",
    "workspace.providers",
    "workspace.strict_local_only_off",
    "workspace.strict_local_only_on",
]


async def test_the_log_is_read_in_pages_without_gaps(site, monkeypatch):  # noqa: F811
    monkeypatch.setattr(activity, "PAGE_SIZE", 3)
    # Several entries at the same moment, across a page's edge.
    moment = datetime.now(UTC)
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        session.add_all([AuditLog(action=f"test.{n}", created_at=moment) for n in range(8)])
        await session.commit()
        expected = set(await session.scalars(select(AuditLog.id)))
    log = await whole_log(site)
    assert len(log) == len(expected) and {uuid.UUID(e["id"]) for e in log} == expected
    times = [e["created_at"] for e in log]
    assert times == sorted(times, reverse=True)

    _, stranger = await site.world.workspace(site.operator, "Other")
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        mine = await session.scalar(select(AuditLog.id))
    other = (await stranger.http.get("/api/auth/me")).json()["workspaces"][0]["id"]
    answer = await stranger.http.get(f"/api/workspaces/{other}/audit", params={"before": str(mine)})
    assert answer.status_code == 404


# Usage


async def test_usage_counts_people_providers_and_limits(site):  # noqa: F811
    boss, base = site.boss, admin_url(site)
    await ready(site, (HOURS, "internal"))
    staff = await site.world.join(boss, site.workspace_id, "staff")
    await ask(boss, site, QUESTION)
    await ask(staff, site, QUESTION)
    await ask(staff, site, QUESTION)
    await boss.http.post(
        f"{base}/invitations", json={"email": "later@example.com", "role": "client"}
    )
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        user = await session.scalar(select(Membership.user_id).where(Membership.role == "staff"))
        now = datetime.now(UTC)
        for days in (5, 40):
            session.add(
                UsageEvent(user_id=user, kind="question", created_at=now - timedelta(days=days))
            )
        await session.commit()
    usage = (await boss.http.get(f"{base}/usage")).json()
    assert (usage["days"], usage["questions_today"], usage["questions_period"]) == (30, 3, 4)
    assert usage["providers"] == [{"provider": "simulated", "answers": 3}]
    by_email = {m["email"]: m for m in usage["members"]}
    assert (by_email[staff.email]["today"], by_email[staff.email]["period"]) == (2, 3)
    assert by_email[boss.email]["daily_quota"] > 0
    assert (usage["pages"], usage["page_limit"]) == (1, 10_000)
    assert (usage["people"], usage["invited"], usage["member_limit"]) == (2, 1, 20)

    members = (await boss.http.get(f"{base}/members")).json()
    theirs = next(m["id"] for m in members if m["email"] == staff.email)
    await boss.http.delete(f"{base}/members/{theirs}")
    usage = (await boss.http.get(f"{base}/usage")).json()
    assert (usage["questions_today"], usage["questions_period"]) == (3, 4)
    assert (usage["former_members_period"], len(usage["members"])) == (3, 1)


# Preset

PRESET = {
    "name_en": "Front desk",
    "name_ar": "الاستقبال",
    "welcome_en": "Ask about the clinic.",
    "welcome_ar": "اسأل عن العيادة.",
    "starters_en": ["When do you open?"],
    "starters_ar": ["متى تفتحون؟"],
}


async def test_a_preset_is_saved_by_admins_and_read_by_members(site):  # noqa: F811
    url = f"{admin_url(site)}/preset"
    client = await site.world.join(site.boss, site.workspace_id, "client")
    empty = (await client.http.get(url)).json()
    assert (empty["name_en"], empty["starters_en"], empty["strict"]) == ("", [], False)
    saved = await site.boss.http.put(url, json=PRESET)
    assert saved.status_code == 200, saved.text
    read = (await client.http.get(url)).json()
    assert {k: read[k] for k in PRESET} == PRESET
    await site.boss.http.put(url, json={})
    assert (await client.http.get(url)).json()["name_en"] == ""


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"name_ar": ""}, "both_languages_required"),
        ({"starters_ar": [" "]}, "both_languages_required"),
        ({"starters_en": ["x"] * 5}, "too_many_starters"),
        ({"welcome_en": "x" * 301}, "invalid_input"),
    ],
)
async def test_a_wrong_preset_is_refused(site, change, code):  # noqa: F811
    answer = await site.boss.http.put(f"{admin_url(site)}/preset", json=PRESET | change)
    assert (answer.status_code, answer.json()["detail"]) == (422, code)


async def test_preset_texts_never_reach_the_model(site):  # noqa: F811
    await ready(site, (HOURS, "internal"))
    canary = {k: "PRESETCANARY" for k in ("name", "welcome", "disclaimer")}
    body = {f"{k}_{lang}": v for k, v in canary.items() for lang in ("en", "ar")}
    answer = await site.boss.http.put(f"{admin_url(site)}/preset", json=body)
    assert answer.status_code == 200, answer.text
    seen = []

    class Watching(Scripted):
        async def stream(self, request):
            seen.append(repr(request))
            async for piece in super().stream(request):
                yield piece

    site.services.pipeline.answers = Watching(["The clinic opens at 8:00 on Sunday [1]."])
    assert (await ask(site.boss, site, QUESTION)).refusal is None
    assert len(seen) == 1 and "PRESETCANARY" not in seen[0]


async def test_strict_grounding_only_raises_the_thresholds(site):  # noqa: F811
    await ready(site, (HOURS, "internal"))
    pipeline, url = site.services.pipeline, f"{admin_url(site)}/preset"
    pipeline.answers = Scripted(["The clinic opens at 8:00 on Sunday [1]."])
    # Between the normal value and the strict one.
    pipeline.verifier = Doubting(0.6)
    pipeline.verifier.strict = VerifierThresholds(0.8, 0.8)
    assert (await ask(site.boss, site, QUESTION)).refusal is None
    assert (await site.boss.http.put(url, json={"strict": True})).status_code == 200
    assert (await ask(site.boss, site, QUESTION)).refusal is not None
    # Strict values below the platform's have no effect.
    pipeline.embedder.strict = type(pipeline.embedder).thresholds
    pipeline.verifier.score = 0.4
    pipeline.verifier.strict = VerifierThresholds(0.1, 0.1)
    assert (await ask(site.boss, site, QUESTION)).refusal == "answer_unconfirmed"


async def test_strict_grounding_needs_measured_values(site):  # noqa: F811
    await ready(site, (HOURS, "internal"))
    pipeline, url = site.services.pipeline, f"{admin_url(site)}/preset"
    assert (await site.boss.http.put(url, json={"strict": True})).status_code == 200
    pipeline.verifier = Doubting(1.0)
    pipeline.verifier.strict = None
    pipeline.answers = Scripted(["The clinic opens at 8:00 on Sunday [1]."])
    # Already strict when the model was changed: refuse, never answer with the normal values.
    assert (await ask(site.boss, site, QUESTION)).refusal == "search_failed"
    assert pipeline.answers.calls == 0
    assert (await site.boss.http.get(url)).json()["strict_available"] is False
    answer = await site.boss.http.put(url, json={"strict": True})
    assert (answer.status_code, answer.json()["detail"]) == (409, "strict_not_available")


async def test_two_first_presets_at_once_leave_one(site):  # noqa: F811
    url = f"{admin_url(site)}/preset"
    answers = await asyncio.gather(*(site.boss.http.put(url, json=PRESET) for _ in range(3)))
    assert {a.status_code for a in answers} <= {200, 409}
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        assert len((await session.scalars(select(Preset))).all()) == 1


# Page limit


async def reserve(site, name="new.pdf"):  # noqa: F811
    return await site.boss.http.post(
        f"{admin_url(site)}/documents",
        json={"file_name": name, "visibility": "public", "no_patient_data": True},
    )


async def send(site, made, content):  # noqa: F811
    ids = made.json()
    return await site.boss.http.put(
        f"{admin_url(site)}/documents/{ids['document_id']}/versions/{ids['version_id']}/file",
        content=content,
    )


async def test_pdf_pages_over_the_limit_are_refused_and_the_file_removed(site):  # noqa: F811
    await operator_sets(site, page_limit=3)
    made = await reserve(site)
    refused = await send(site, made, samples.pdf(4))
    assert (refused.status_code, refused.json()["detail"]) == (409, "page_limit_reached")
    key = f"{site.workspace_id}/{made.json()['version_id']}"
    assert not site.services.files.local_path(key).exists()
    assert (await send(site, await reserve(site), samples.pdf(3))).status_code == 200
    # Full now, so the next upload stops before the file is sent.
    full = await reserve(site)
    assert (full.status_code, full.json()["detail"]) == (409, "page_limit_reached")


async def test_two_uploads_at_once_cannot_share_the_last_pages(site):  # noqa: F811
    await operator_sets(site, page_limit=3)
    reserved = [await reserve(site) for _ in range(3)]
    content = samples.pdf(2)
    answers = await asyncio.gather(*(send(site, made, content) for made in reserved))
    assert sorted(a.status_code for a in answers) == [200, 409, 409]


async def test_text_files_are_checked_when_their_pages_are_known(site):  # noqa: F811
    await operator_sets(site, page_limit=1)
    long = samples.long_text(30_000).encode()
    ids = await upload(site.boss, site.workspace_id, "long.txt", long)
    await process(site)
    url = f"{admin_url(site)}/documents/{ids['document_id']}"
    failed = (await site.boss.http.get(url)).json()
    assert (failed["state"], failed["error"]) == ("failed", "page_limit_reached")
    # It takes up no pages, so a small one fits.
    await upload(site.boss, site.workspace_id, "hours.txt", HOURS.encode())
    await process(site)
    states = [d["state"] for d in (await site.boss.http.get(f"{admin_url(site)}/documents")).json()]
    assert sorted(states) == ["failed", "searchable"]


async def test_a_lower_limit_removes_nothing_and_a_replacement_fits(site):  # noqa: F811
    first = await upload(site.boss, site.workspace_id, "a.pdf", samples.text_pdf(pages(2)))
    waiting = await upload(site.boss, site.workspace_id, "b.pdf", samples.text_pdf(pages(2)))
    await operator_sets(site, page_limit=4)
    # Full, but a replacement of the same size takes its old version's place.
    await process(site)
    await upload(
        site.boss,
        site.workspace_id,
        "a2.pdf",
        samples.text_pdf(pages(2)),
        document_id=first["document_id"],
    )
    await operator_sets(site, page_limit=1)
    await process(site)
    listed = (await site.boss.http.get(f"{admin_url(site)}/documents")).json()
    assert {d["state"] for d in listed} == {"searchable"} and len(listed) == 2
    answer = await site.boss.http.post(
        f"{admin_url(site)}/documents/{waiting['document_id']}/versions",
        json={"file_name": "b2.pdf", "no_patient_data": True},
    )
    assert (answer.status_code, answer.json()["detail"]) == (409, "page_limit_reached")
    # Deleting makes room at once.
    for d in listed:
        await site.boss.http.delete(f"{admin_url(site)}/documents/{d['id']}")
    assert (await reserve(site)).status_code == 201


def pages(count: int) -> list:
    line = "The clinic opens at eight in the morning from Sunday to Thursday."
    return [[(72, 760 - 20 * n, line) for n in range(8)] for _ in range(count)]


# Member limit


async def invite(site, email):  # noqa: F811
    return await site.boss.http.post(
        f"{admin_url(site)}/invitations", json={"email": email, "role": "client"}
    )


async def test_invitations_count_towards_the_member_limit(site):  # noqa: F811
    await operator_sets(site, member_limit=2)
    first = await invite(site, "one@example.com")
    assert first.status_code == 201
    # The same person again takes no second place.
    assert (await invite(site, "one@example.com")).status_code == 201
    refused = await invite(site, "two@example.com")
    assert (refused.status_code, refused.json()["detail"]) == (409, "member_limit_reached")
    for open_one in (await site.boss.http.get(f"{admin_url(site)}/invitations")).json():
        await site.boss.http.delete(f"{admin_url(site)}/invitations/{open_one['id']}")
    assert (await invite(site, "two@example.com")).status_code == 201


async def test_two_invitations_at_once_cannot_share_the_last_place(site):  # noqa: F811
    await operator_sets(site, member_limit=2)
    answers = await asyncio.gather(*(invite(site, f"p{n}@example.com") for n in range(4)))
    assert sorted(a.status_code for a in answers) == [201, 409, 409, 409]


async def test_a_lower_limit_stops_accepting_until_there_is_room(site):  # noqa: F811
    people = [site.world.person() for _ in range(3)]
    for person in people:
        assert (await invite(site, person.email)).status_code == 201
    await operator_sets(site, member_limit=2)

    async def accept(person):
        return await person.http.post(
            "/api/auth/invitation/accept",
            json={
                "token": site.world.mail_token(person.email),
                "password": "correct-horse-battery",
            },
        )

    answers = await asyncio.gather(*(accept(p) for p in people))
    assert sorted(a.status_code for a in answers) == [204, 409, 409]
    late = people[[a.status_code for a in answers].index(409)]
    assert (await accept(late)).json()["detail"] == "member_limit_reached"
    # The invitation was not used up. Whoever lost the race already has an account.
    await operator_sets(site, member_limit=3)
    assert (await late.login()).status_code == 204
    assert (await accept(late)).status_code == 204
    # Lowering it below what is there removes nobody.
    await operator_sets(site, member_limit=1)
    assert len((await site.boss.http.get(f"{admin_url(site)}/members")).json()) == 3


# Reports


async def test_reviewed_reports_move_behind_the_waiting_ones(site):  # noqa: F811
    await add_key(site)
    for _ in range(2):
        reply = await ask(site.boss, site, "Hello")
        await site.boss.http.post(
            f"{site.base}/messages/{reply.message}/report", json={"reason": "other"}
        )
    newest, older = (await site.boss.http.get(f"{site.base}/reports")).json()
    assert newest["reviewed"] is False
    url = f"{site.base}/reports/{newest['id']}/review"
    for _ in range(2):
        assert (await site.boss.http.put(url, json={"reviewed": True})).status_code == 204
    listed = (await site.boss.http.get(f"{site.base}/reports")).json()
    assert [(r["id"], r["reviewed"]) for r in listed] == [
        (older["id"], False),
        (newest["id"], True),
    ]
    log = [e["action"] for e in await whole_log(site)]
    assert log.count("answer.report_reviewed") == 1
