"""Asks the workspace's own answer model to translate the invented questions, once each.

Not part of the app. Each run is paid and needs approval first:

    python -m tests.translated_calls <replies.json>

Only invented questions are sent, through the same provider gate, prompts and time limit as in
the app. Whether the replies help is measured without any call, by `test_translated_search`.

It stops before `BUDGET` could be passed, counting the tokens the provider reports. A call that
reports none, such as one that ran out of time, counts as the most a call can cost. What must be
complete comes first; the rest is in a fixed random order, so a stop leaves a fair sample.
"""

import asyncio
import json
import random
import sys
import time
from contextvars import ContextVar
from dataclasses import replace
from datetime import date
from pathlib import Path

from sqlalchemy import select

from app.core.config import AnswerBackend, Settings
from app.core.crypto import build_box
from app.core.safe_http import SafeClient
from app.db.models import ChatSettings, Provider, Workspace
from app.db.session import Database, Scope
from app.providers import ProviderError, chat
from app.rag import followup, translate
from app.rag.language import detect
from app.rag.models import build_answer_models
from tests.followup_set import TALKS
from tests.test_passage_cut import wrong_sentences
from tests.translated_set import ASKED

MAX_CALLS = 400
AT_ONCE = 4
# Dollars, set by the owner. The prices are for a million tokens in and out, until 2026-12-31.
# 0.50 for both runs together; the first took at most 0.1233.
BUDGET = 0.37
MODEL, PRICES, PRICES_END = "gemini-3.8-flash", (0.75, 3.75), date(2026, 12, 31)
# No prompt here is near this many tokens.
MOST = (2000 * PRICES[0] + chat.REASONING_OUTPUT_TOKENS * PRICES[1]) / 1e6
_usage: ContextVar[dict] = ContextVar("usage")
# Of the questions with a known best, one in so many is asked. The rest are only searched with a
# person's translation.
SHARE = {
    "own across": 2,
    "follow_up across": 1,
    "named across": 8,
    "own within": 8,
    "named within": 16,
}
# Each prompt gets look-alike questions that the one before it was not asked.
TURN = int(translate.TRANSLATE_VERSION.rsplit("-", 1)[1]) - 1
PROMPTS = f"{followup.REWRITE_VERSION}+{translate.TRANSLATE_VERSION}"


def sample() -> list:
    kinds: dict[str, list] = {}
    for a in ASKED:
        kinds.setdefault(f"{a.kind} {'across' if '->' in a.direction else 'within'}", []).append(a)
    return [a for kind, asked in kinds.items() for a in asked[TURN % SHARE[kind] :: SHARE[kind]]]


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


def in_order(calls: dict) -> list[str]:
    first = [key for key in calls if not key.startswith("set:")]
    rest = [key for key in calls if key.startswith("set:")]
    random.Random(121).shuffle(rest)
    return first + rest


def count_tokens() -> None:
    """Keep the token counts in the events, which the app has no use for."""
    adapter = chat._ADAPTERS[Provider.GEMINI]

    def delta(event: dict) -> tuple[str, bool]:
        _usage.get().update(event.get("usageMetadata") or {})
        return adapter.delta(event)

    chat._ADAPTERS[Provider.GEMINI] = replace(adapter, delta=delta)


def cost(usage: dict, failed: bool) -> float:
    if failed or "promptTokenCount" not in usage:
        return MOST
    out = usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0)
    return (usage["promptTokenCount"] * PRICES[0] + out * PRICES[1]) / 1e6


async def run() -> dict:
    calls = requests()
    assert len(calls) <= MAX_CALLS and date.today() <= PRICES_END
    assert max(len(a) + len(b) for a, b in calls.values()) < 6000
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
    if (model.provider, chosen.model) != ("gemini", MODEL):
        raise SystemExit("The prices are for another model")
    count_tokens()
    rows, places, stop = {}, asyncio.Semaphore(AT_ONCE), False
    spent, running = 0.0, 0

    async def call(key: str, system: str, user: str) -> None:
        nonlocal stop, spent, running
        async with places:
            stop = stop or spent + (running + 1) * MOST > BUDGET
            if stop:
                return
            running += 1
            _usage.set(usage := {})
            started, reply, error = time.monotonic(), "", None
            try:
                reply = await model.rewrite(system, user)
            except ProviderError as failure:
                error = failure.code
                stop = error == "key_rejected"
            ms = int((time.monotonic() - started) * 1000)
            rows[key] = {"reply": reply, "error": error, "ms": ms}
            running -= 1
            spent += cost(usage, error is not None)

    await asyncio.gather(*(call(key, *calls[key]) for key in in_order(calls)))
    return {
        "provider": model.provider,
        "model": chosen.model,
        "prompt": PROMPTS,
        "dollars_at_most": round(spent, 4),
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
    print(f"of {len(requests())} planned; at most {saved['dollars_at_most']} dollars")
    print(f"typical {times[len(times) // 2]} ms, 95% {times[int(len(times) * 0.95)]} ms")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
