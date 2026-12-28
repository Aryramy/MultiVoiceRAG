"""Asks the workspace's own answer model to translate the invented questions, once each.

Not part of the app. Each run is paid and needs approval first:

    python -m tests.translated_calls <replies.json>

Only invented questions are sent, through the same provider gate, prompts and time limit as in
the app. Whether the replies help is measured without any call, by `test_translated_search`.
"""

import asyncio
import json
import sys
import time
from pathlib import Path

from sqlalchemy import select

from app.core.config import AnswerBackend, Settings
from app.core.crypto import build_box
from app.core.safe_http import SafeClient
from app.db.models import ChatSettings, Workspace
from app.db.session import Database, Scope
from app.providers import ProviderError
from app.rag import followup, translate
from app.rag.language import detect
from app.rag.models import build_answer_models
from tests.followup_set import TALKS
from tests.test_passage_cut import wrong_sentences
from tests.translated_set import ASKED

MAX_CALLS = 400
AT_ONCE = 4
# Of the questions with a known best, one in so many is asked. The rest are only searched with a
# person's translation.
SHARE = {
    "own across": 2,
    "follow_up across": 1,
    "named across": 8,
    "own within": 8,
    "named within": 16,
}
PROMPTS = f"{followup.REWRITE_VERSION}+{translate.TRANSLATE_VERSION}"


def sample() -> list:
    kinds: dict[str, list] = {}
    for a in ASKED:
        kinds.setdefault(f"{a.kind} {'across' if '->' in a.direction else 'within'}", []).append(a)
    return [a for kind, asked in kinds.items() for a in asked[:: SHARE[kind]]]


def requests() -> dict[str, tuple[str, str]]:
    """The system and user text of each call, as the pipeline makes them."""

    def first(question: str) -> tuple[str, str]:
        return translate.system_text(detect(question)), translate.user_text(question)

    def later(question: str, earlier: tuple[str, ...]) -> tuple[str, str]:
        system = followup.system_text(detect(question), True)
        return system, followup.user_text(question, followup.usable(list(earlier)))

    out = {
        f"set:{a.id}": later(a.question, a.earlier) if a.earlier else first(a.question)
        for a in sample()
    }
    out |= {f"talk:{t.id}": later(t.question, t.earlier) for t in TALKS}
    # One call for each question, however many wrong sentences are tried on it.
    return out | {f"wrong:{w['question']}": first(w["question"]) for w in wrong_sentences()}


async def run() -> dict:
    calls = requests()
    assert len(calls) <= MAX_CALLS
    settings = Settings()
    if settings.hosted or settings.answer_backend is not AnswerBackend.PROVIDER:
        raise SystemExit("Needs VR_ANSWER_BACKEND=provider, on the laptop")
    database = Database(settings.database_url)
    async with database.session(Scope(operator=True)) as session:
        [workspace] = (await session.scalars(select(Workspace.id))).all()
    client = SafeClient(settings.allow_private_endpoints)
    async with database.session(Scope(workspace)) as session:
        chosen = await session.scalar(select(ChatSettings))
        models = build_answer_models(settings, build_box(settings), client)
        model = await models.model(session, chosen)
        await session.commit()
    await database.close()
    rows, places, stop = {}, asyncio.Semaphore(AT_ONCE), False

    async def call(key: str, system: str, user: str) -> None:
        nonlocal stop
        async with places:
            if stop:
                return
            started, reply, error = time.monotonic(), "", None
            try:
                reply = await model.rewrite(system, user)
            except ProviderError as failure:
                error = failure.code
                stop = error == "key_rejected"
            ms = int((time.monotonic() - started) * 1000)
            rows[key] = {"reply": reply, "error": error, "ms": ms}

    await asyncio.gather(*(call(key, *texts) for key, texts in calls.items()))
    return {
        "provider": model.provider,
        "model": chosen.model,
        "prompt": PROMPTS,
        "replies": {key: rows[key] for key in calls if key in rows},
    }


def main(file: Path) -> None:
    if file.exists():
        raise SystemExit("The file exists: these calls were already made")
    saved = asyncio.run(run())
    file.write_text(json.dumps(saved, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    rows = saved["replies"]
    failed = sum(bool(r["error"]) for r in rows.values())
    times = sorted(r["ms"] for r in rows.values())
    print(f"{saved['provider']} {saved['model']}: {len(rows)} calls, {failed} failed")
    print(f"typical {times[len(times) // 2]} ms, 95% {times[int(len(times) * 0.95)]} ms")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
