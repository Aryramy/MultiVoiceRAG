"""Asks the workspace's own answer model what invented follow-up questions are about, once each.

Not part of the app. Each run is paid and needs approval first:

    python -m tests.router_calls <replies.json>

Only the invented questions, titles and column names below are sent, through the same provider
gate, prompt and time limit as in the app. No document is read and no question is answered: it
shows how often the right document is chosen, by the model alone and with the rule of D145.
"""

import asyncio
import json
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select

from app.core.config import AnswerBackend, Settings
from app.core.crypto import build_box
from app.core.safe_http import SafeClient
from app.db.models import ChatSettings, Workspace
from app.db.session import Database, Scope
from app.providers import ProviderError
from app.rag import router
from app.rag.language import detect
from app.rag.models import build_answer_models
from app.rag.router import Listed, Turn

MAX_CALLS = 20


def _sheet(name: str, *columns: str) -> dict:
    return {"table": name, "rows": 8, "columns": [{"name": c, "type": "TEXT"} for c in columns]}


MENU = Listed(uuid.uuid4(), "Restaurant Food Menu.pdf", "pdf", 3)
GARDEN = Listed(
    uuid.uuid4(),
    "palm-garden.xlsx",
    "xlsx",
    2,
    (
        _sheet("Services", "Code", "Service", "Price", "Area"),
        _sheet("Stock", "Item", "Quantity", "Price"),
    ),
)
POLICY = Listed(uuid.uuid4(), "Leave Policy.docx", "docx", 6)
SHELF = [GARDEN, POLICY, MENU]
SOUP = Turn("How much is the lentil soup?", (MENU.id,))
SOUP_AR = Turn("كم سعر شوربة العدس؟", (MENU.id,))
HEDGE = Turn("How much is hedge trimming?", (GARDEN.id,))
LEAVE = Turn("How many days of annual leave do I get?", (POLICY.id,))


@dataclass(frozen=True)
class Case:
    question: str
    earlier: tuple[Turn, ...]
    # The document it is about. None: all of them.
    about: Listed | None


CASES = (
    Case("Any item below 149?", (SOUP,), MENU),
    Case("Any item below 149", (SOUP,), MENU),
    Case("Which ones are under 100?", (SOUP,), MENU),
    Case("What is the cheapest?", (SOUP,), MENU),
    Case("And the most expensive one?", (SOUP,), MENU),
    Case("How many items are there?", (SOUP,), MENU),
    Case("List everything above 200", (HEDGE, SOUP), MENU),
    Case("هل يوجد صنف أقل من 149؟", (SOUP_AR,), MENU),
    Case("ما هو الأرخص؟", (SOUP_AR,), MENU),
    Case("ما الأصناف التي يزيد سعرها عن 200؟", (SOUP_AR,), MENU),
    Case("Anything below 100?", (HEDGE,), GARDEN),
    Case("What is the cheapest?", (SOUP, HEDGE), GARDEN),
    Case("Sum it up", (LEAVE,), POLICY),
    # About something else than the last answer.
    Case("Which garden services cost less than 100?", (SOUP,), GARDEN),
    Case("Which services cost less than 100?", (SOUP,), GARDEN),
    Case("Sum up the leave policy", (SOUP,), POLICY),
    Case("Which dishes cost less than 150?", (HEDGE,), MENU),
    Case("Sum up all documents", (SOUP,), None),
    Case("لخص جميع المستندات", (SOUP_AR,), None),
    # Nothing was asked before.
    Case("Which dishes cost less than 150?", (), MENU),
)


def _judge(reply: str, case: Case, ruled: bool) -> str:
    """right, wrong, or open: all documents are read although one is meant."""
    shown = router.listed(SHELF, case.earlier)
    data = json.loads(reply[reply.find("{") : reply.rfind("}") + 1])
    if not ruled:
        data["all_documents"] = True
    plan = router.read(
        json.dumps(data), case.question, case.earlier, shown, detect(case.question), True
    )
    if not plan.documents:
        return "right" if case.about is None else "open"
    return "right" if case.about and plan.documents == (case.about.id,) else "wrong"


async def run() -> dict:
    assert len(CASES) <= MAX_CALLS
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
    rows = []
    for case in CASES:
        row = {"question": case.question, "reply": "", "alone": "failed", "ruled": "failed"}
        try:
            row["reply"] = await model.rewrite(
                router.system_text(detect(case.question), True, True),
                router.user_text(case.question, case.earlier, router.listed(SHELF, case.earlier)),
            )
            row["alone"] = _judge(row["reply"], case, False)
            row["ruled"] = _judge(row["reply"], case, True)
        except ProviderError as failure:
            row["error"] = failure.code
        except ValueError:
            row["error"] = "not_the_json_asked_for"
        rows.append(row)
        if row.get("error") == "key_rejected":
            break
    await database.close()
    return {
        "provider": model.provider,
        "model": chosen.model,
        "prompt": router.ROUTE_VERSION,
        "rows": rows,
    }


def main(file: Path) -> None:
    if file.exists():
        raise SystemExit("The file exists: these calls were already made")
    saved = asyncio.run(run())
    file.write_text(json.dumps(saved, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{saved['provider']} {saved['model']} {saved['prompt']}: {len(saved['rows'])} calls")
    for way in ("alone", "ruled"):
        found = [row[way] for row in saved["rows"]]
        print(way, {kind: found.count(kind) for kind in ("right", "open", "wrong", "failed")})


if __name__ == "__main__":
    main(Path(sys.argv[1]))
