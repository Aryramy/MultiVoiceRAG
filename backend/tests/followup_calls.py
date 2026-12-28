"""Asks the workspace's own answer model to complete the invented follow-up questions, once each.

Not part of the app. Each run is paid and needs approval first:

    python -m tests.followup_calls <replies.json>

Only the invented questions of `followup_set` are sent, through the same provider gate, prompt
and time limit as in the app. The saved file holds the model's replies to invented questions.
Whether they find the right passage is measured without any call, by `test_followup_search`.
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
from app.rag import followup
from app.rag.models import build_answer_models
from tests.followup_set import TALKS

MAX_CALLS = 100


async def run() -> dict:
    assert len(TALKS) <= MAX_CALLS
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
    rows = {}
    for talk in TALKS:
        started, reply, error = time.monotonic(), "", None
        try:
            reply = await model.rewrite(
                followup.system_text(talk.language),
                followup.user_text(talk.question, followup.usable(list(talk.earlier))),
            )
        except ProviderError as failure:
            error = failure.code
        ms = int((time.monotonic() - started) * 1000)
        rows[talk.id] = {"reply": reply, "error": error, "ms": ms}
        if error == "key_rejected":
            break
    await database.close()
    return {
        "provider": model.provider,
        "model": chosen.model,
        "prompt": followup.REWRITE_VERSION,
        "replies": rows,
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
