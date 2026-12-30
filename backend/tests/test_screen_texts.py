"""Every reason the documents screen can show exists in English and in Arabic.

The frontend has no test runner, so this reads `frontend/lib/i18n.ts` as text and checks it
against the codes the backend can send.
"""

import re
from pathlib import Path

import pytest

from app.db.models import VersionState, Visibility
from tests.test_admin import ACTIONS

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "backend" / "app"
I18N = (ROOT / "frontend" / "lib" / "i18n.ts").read_text(encoding="utf-8")

# From HANDOFF: the codes the documents screen must translate.
HANDOFF_CODES = [
    "strict_local_only",
    "provider_not_allowed",
    "ocr_not_set_up",
    "ocr_allowance_exceeded",
    "ocr_allowance_used",
    "estimate_changed",
    "ocr_not_possible",
    "gemini_paid_tier_required",
    "model_cannot_read_images",
    "model_unavailable",
    "no_key",
    "replacement_in_progress",
    "version_is_searchable",
]
# What a voice session can end with, or say about one question. The last ones come from the
# browser itself (frontend/lib/voice-client.ts).
VOICE_CODES = [
    "voice_not_set_up",
    "audio_too_long",
    "voice_not_supported",
    "speech_not_available",
    "speech_model_unavailable",
    "speech_refused",
    "provider_no_credit",
    "provider_no_private_host",
    "provider_rate_limited",
    "microphone_blocked",
    "microphone_missing",
    "microphone_unavailable",
    "voice_unreachable",
    "voice_no_worker",
    "voice_ended",
]


def keys(block_start: str) -> dict[str, str]:
    start = I18N.index(block_start)
    body = I18N[start : I18N.index("\n};", start)]
    # A text may sit on the next line after its key.
    found = re.findall(r'^  (\w+):\s*\n?\s*"((?:[^"\\]|\\.)*)",?$', body, flags=re.MULTILINE)
    return dict(found)


ENGLISH = keys("const en = {")
ARABIC = keys("const ar: Record<Key, string> = {")


def sent_by_the_backend() -> set[str]:
    patterns = [
        r'fail\(\d+, "(\w+)"',
        r'OcrBlocked\("(\w+)"',
        r'PauseOcr\("(\w+)"',
        r'_fail\(session, lease, "(\w+)"',
        r'UploadRejected\("(\w+)"',
        r'ParseFailed\("(\w+)"',
        r'ProviderError\("(\w+)"',
        r'error_code="(\w+)"',
    ]
    codes = set()
    for name in (
        "api/activity.py",
        "api/auth.py",
        "api/chat.py",
        "api/documents.py",
        "api/ocr.py",
        "api/preset.py",
        "api/voice.py",
        "api/workspaces.py",
        "ingestion/ocr_plan.py",
        "ingestion/worker.py",
        "ingestion/uploads.py",
        "ingestion/deletion.py",
        "providers/gate.py",
        "providers/speech.py",
        "providers/vision.py",
        "voice/speech.py",
        "voice/turn.py",
    ):
        source = (APP / name).read_text(encoding="utf-8")
        for pattern in patterns:
            codes.update(re.findall(pattern, source))
    return codes


def test_the_two_languages_have_the_same_keys():
    assert len(ENGLISH) > 200
    assert ENGLISH.keys() == ARABIC.keys()
    assert [k for k, v in ARABIC.items() if not v.strip()] == []


@pytest.mark.parametrize("code", HANDOFF_CODES + VOICE_CODES)
def test_each_listed_error_has_a_message_in_both_languages(code):
    assert ENGLISH[f"error_{code}"].strip()
    assert ARABIC[f"error_{code}"].strip()


def test_every_code_the_document_endpoints_can_send_is_translated():
    # Guards the scan itself: if the patterns stop matching, an empty list would pass.
    assert {
        "estimate_changed",
        "ocr_needed",
        "file_missing",
        "file_too_large",
    } <= sent_by_the_backend()
    missing = sorted(
        code
        for code in sent_by_the_backend()
        if f"error_{code}" not in ENGLISH and f"reason_{code}" not in ENGLISH
    )
    assert missing == []


def test_every_audit_action_is_listed_and_has_a_text():
    groups = sorted({action.split(".")[0] for action in ACTIONS})
    pattern = rf'"((?:{"|".join(groups)})\.[a-z_.]+)"'
    written = set()
    for path in (APP / "api").glob("*.py"):
        written.update(re.findall(pattern, path.read_text(encoding="utf-8")))
    # These two are put together from a part and a value.
    built = ("member.role.", "workspace.strict_local_only_")
    assert {a for a in written if a not in built and not a.endswith(".")} <= set(ACTIONS)
    # Written before Phase 6 under another name.
    for action in [*ACTIONS, "membership.quota_changed"]:
        key = "audit_" + action.replace(".", "_")
        assert ENGLISH.get(key, "").strip() and ARABIC.get(key, "").strip(), key


def test_every_state_and_visibility_has_a_label():
    for state in VersionState:
        assert f"state_{state.value}" in ARABIC
    for visibility in Visibility:
        assert f"visibility_{visibility.value}" in ARABIC


def test_texts_keep_their_placeholders_in_arabic():
    """A placeholder lost in translation would show a blank where a number or name belongs."""
    for key, english in ENGLISH.items():
        assert sorted(re.findall(r"\{(\w+)\}", english)) == sorted(
            re.findall(r"\{(\w+)\}", ARABIC[key])
        ), key


def test_a_reason_that_means_something_else_as_an_error_has_its_own_text():
    # `too_many_attempts` is also the sign-in lock-out; a version that failed three times must not
    # say "wait 15 minutes".
    assert "15 minutes" in ENGLISH["error_too_many_attempts"]
    assert "15" not in ENGLISH["reason_too_many_attempts"]
