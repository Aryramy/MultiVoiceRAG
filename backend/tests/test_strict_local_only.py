"""A `strict_local_only` workspace sends nothing outside, whatever is saved in its settings.

Here the app's real provider code is wired in, for answers, checking and speech, with saved keys.
Nothing is replaced but the lookup of host names, which every outside call needs first: it is
noted and fails. The same questions in a normal workspace do reach for a provider, so the note
works. Runs on both databases.
"""

import socket
import uuid
from pathlib import Path

import pytest

import app
from app.core.config import AnswerBackend, SpeechBackend
from app.core.safe_http import SafeClient
from app.rag import replies
from app.rag.judges import build_judges
from app.rag.models import build_answer_models
from app.voice.speech import build_voices, recording_of
from app.voice.turn import Failed
from tests.ingestion_support import change_workspace
from tests.test_chat import (  # noqa: F401 (site is a fixture)
    ARABIC_HOURS,
    CHECKED,
    HOURS,
    add_key,
    ask,
    choose,
    ready,
    site,
)
from tests.test_voice import (
    add_speech_key,
    answers,
    listen,
    new_turn,
    saved_messages,
    settings_url,
    voice_ready,
)

ENGLISH = "When does the Northwind clinic open on Sunday?"
ARABIC = "متى تفتح عيادة الواحة أبوابها يوم السبت؟"
LOCAL = {"provider": "compatible", "model": "local-model"}
NO_CHECK = {"check_provider": None, "check_model": None, "check_paid_tier_confirmed": False}


@pytest.fixture
def looked_up(monkeypatch) -> list[str]:
    """Every host name that was looked up, except this machine's own."""
    found, real = [], socket.getaddrinfo

    def getaddrinfo(host, *args, **kwargs):
        if host in ("localhost", "127.0.0.1", "::1"):
            return real(host, *args, **kwargs)
        found.append(host)
        raise socket.gaierror("No outside calls in tests")

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return found


def use_real_providers(site):  # noqa: F811
    services, http = site.services, SafeClient()
    settings = services.settings.model_copy(
        update={
            "answer_backend": AnswerBackend.PROVIDER,
            "speech_backend": SpeechBackend.PROVIDER,
        }
    )
    services.pipeline.answers = build_answer_models(settings, services.box, http)
    services.pipeline.judges = build_judges(settings, services.box, http)
    return build_voices(settings, services.box, http)


async def strict(site, on: bool = True) -> None:  # noqa: F811
    await change_workspace(
        site.services.database, uuid.UUID(site.workspace_id), strict_local_only=on
    )


@pytest.mark.parametrize(
    ("chosen", "refusal"),
    [
        # As a strict workspace is set up: its own server answers, and none can check.
        (LOCAL | NO_CHECK, "no_local_check"),
        # Saved before the workspace became strict.
        (LOCAL | CHECKED, "check_not_allowed"),
        ({"provider": "openai"} | CHECKED, "model_not_allowed"),
        ({"provider": "gemini", "paid_tier_confirmed": True} | CHECKED, "model_not_allowed"),
    ],
)
async def test_a_strict_workspace_refuses_in_writing_without_any_call(
    site,  # noqa: F811
    looked_up,
    chosen,
    refusal,
):
    await ready(site, (HOURS, "internal"), (ARABIC_HOURS, "internal"))
    await add_key(site, "compatible", "local-model")
    await choose(site, **chosen)
    await strict(site)
    use_real_providers(site)
    for question, language in ((ENGLISH, "en"), (ARABIC, "ar")):
        reply = await ask(site.boss, site, question)
        # A follow-up is completed and translated by a model, if one may be asked.
        again = await ask(site.boss, site, question, reply.conversation)
        for one in (reply, again):
            assert one.refusal == refusal and one.sentences == []
            said = next(data["text"] for kind, data in one.events if kind == "refusal")
            assert said == replies.REFUSALS[refusal][language]
    assert looked_up == []


async def test_a_strict_workspace_is_not_heard_or_spoken_to_from_outside(site, looked_up):  # noqa: F811
    await voice_ready(site, (HOURS, "internal"))
    await strict(site)
    voices = use_real_providers(site)
    for question in (ENGLISH, ARABIC):
        events = await listen(await new_turn(site, voices), recording_of(question))
        assert events == [Failed("strict_local_only")]
    assert looked_up == []


@pytest.mark.parametrize(("question", "language"), [(ENGLISH, "en"), (ARABIC, "ar")])
async def test_a_strict_workspace_with_its_own_speech_says_why_it_cannot_answer(
    site,  # noqa: F811
    looked_up,
    question,
    language,
):
    """The simulated voice stands for its own speech server."""
    await ready(site, (HOURS, "internal"), (ARABIC_HOURS, "internal"))
    await add_speech_key(site, "compatible", voices=())
    speech = {
        "stt_provider": "compatible",
        "stt_model": "a/hear",
        "tts_provider": "compatible",
        "tts_model": "a/speak",
        "tts_voice": "own",
    }
    assert (await site.boss.http.put(settings_url(site), json=speech)).status_code == 200
    await choose(site, **LOCAL, **NO_CHECK)
    await strict(site)
    use_real_providers(site)
    events = await listen(await new_turn(site), recording_of(question))
    text = replies.REFUSALS["no_local_check"][language]
    assert [s.text for s in answers(events)] == [text]
    assert (await saved_messages(site))[-1].refusal == "no_local_check"
    assert looked_up == []


async def test_the_same_question_in_a_normal_workspace_does_reach_out(site, looked_up):  # noqa: F811
    """Otherwise the tests above would pass with a note that never works."""
    await ready(site, (HOURS, "internal"))
    use_real_providers(site)
    reply = await ask(site.boss, site, ENGLISH)
    assert reply.refusal == "generation_failed" and reply.sentences == []
    assert set(looked_up) == {"api.openai.com"}


def test_only_known_files_can_open_a_connection():
    """Everything a workspace sends goes through `core/safe_http.py`. The other two are the model
    download, a command an operator runs, and the voice worker, which calls our own API."""
    opens = ("httpx.Client(", "httpx.AsyncClient(", "urlopen(", "create_connection(", "requests.")
    folder = Path(app.__file__).parent
    found = {
        path.relative_to(folder).as_posix()
        for path in folder.rglob("*.py")
        if any(word in path.read_text("utf-8") for word in opens)
    }
    assert found == {"core/safe_http.py", "adapters/model_files.py", "voice/worker.py"}
