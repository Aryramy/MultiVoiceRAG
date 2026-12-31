"""Questions about a spreadsheet, from the question to the cited answer (app.rag.table_sql).

The replies of the models are scripted: the router names the document, the query model writes these
queries, and what the answer model is given is looked at. So these tests show what happens with a
reply, not how well a real model writes one. In standard mode, the v1 default. Both databases.
"""

import json
import logging
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select, update

from app.api.voice_worker import _cited
from app.core.config import Settings, VerificationMode
from app.db.models import Document, DocumentVersion, UsageEvent, Visibility
from app.db.session import Scope
from app.ingestion import tabular
from app.providers import ProviderError
from app.rag import router, table_sql
from app.rag.prompt import MAX_LIST_SENTENCES, PART, TABLE, WHOLE, Reading, system_text
from app.rag.router import Listed
from app.voice.speech import recording_of
from tests import tabular_set
from tests.tabular_set import ORDERS_FILE, SERVICES, STOCK, WORKBOOK, workbook
from tests.test_chat import HOURS, add_key, ask, choose, ready, site  # noqa: F401 (a fixture)
from tests.test_document_lifecycle import process, upload
from tests.test_routing import MENU, SOUP, Routing
from tests.test_strict_local_only import (  # noqa: F401 (looked_up is a fixture)
    LOCAL,
    NO_CHECK,
    looked_up,
    strict,
    use_real_providers,
)
from tests.test_voice import answers, listen, new_turn, voice_ready

BELOW = "Which services cost less than 100?"
BELOW_SQL = 'SELECT "Service", "Price" FROM "Services" WHERE "Price" < 100'
ANSWER = "Two services cost less than 100: hedge trimming and leaf clearing [1]."


@pytest.fixture
def settings(settings) -> Settings:
    return settings.model_copy(update={"verification_mode": VerificationMode.STANDARD})


class Querying(Routing):
    """Its queries are taken one by one. The last one is given again when asked for more."""

    def __init__(self, *queries, pieces=(ANSWER,)) -> None:
        super().__init__(pieces)
        self.queries, self.told = list(queries), []

    def ask(self, question, *queries, titles=(WORKBOOK,), translated="", route="table_sql"):
        self.queries, self.told = list(queries), []
        self.requests.clear()
        self.will(question, route, titles, translated)

    async def query(self, system, user):
        self.told.append(user)
        reply = self.queries.pop(0) if len(self.queries) > 1 else self.queries[0]
        if isinstance(reply, Exception):
            raise reply
        if callable(reply):
            reply = await reply()
        if reply.startswith("{") or not reply:
            return reply
        return json.dumps({"sql": reply, "cannot_answer_reason": ""}, ensure_ascii=False)

    @property
    def given(self) -> SimpleNamespace:
        """What the answer model got last."""
        request = self.requests[-1]
        return SimpleNamespace(request=request, system=request.system, user=request.user)


async def with_tables(site, *others, visibility="internal", orders=False) -> Querying:  # noqa: F811
    """The invented workbook, and other documents."""
    await ready(site, *others)
    await upload(site.boss, site.workspace_id, WORKBOOK, workbook(), visibility)
    if orders:
        await upload(site.boss, site.workspace_id, ORDERS_FILE, tabular_set.orders(), "public")
    await process(site)
    model = site.services.pipeline.answers = Querying(BELOW_SQL)
    return model


async def usage(site) -> dict[str, int]:  # noqa: F811
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        rows = await session.execute(
            select(UsageEvent.kind, func.count()).group_by(UsageEvent.kind)
        )
        return dict(rows.tuples().all())


# What the router is told


def test_the_router_sees_sheets_and_columns_but_no_rows(tmp_path):
    path = tmp_path / "f.xlsx"
    path.write_bytes(workbook())
    sheets = tuple(tabular.convert(path, "xlsx", tmp_path / "t.sqlite")["tables"])
    book = Listed(uuid.uuid4(), WORKBOOK, "xlsx", 2, sheets)
    plain = Listed(uuid.uuid4(), "Hours.pdf", "pdf", 2)
    text = router.user_text(BELOW, [], router.listed([book, plain], []))
    assert f'<document id="d1" type="xlsx" pages="2">{WORKBOOK}</document>' in text
    assert '<sheet document="d1" name="Services" rows="8">Code (TEXT), Service (TEXT)' in text
    assert f'<sheet document="d1" name="{STOCK}" rows="5">الصنف (TEXT)' in text
    assert "Lawn mowing" not in text and "مقص" not in text
    # The route is offered only where it can be taken.
    assert '"table_sql"' in router.system_text("en", tables=True)
    assert "table_sql" not in router.system_text("en")

    # A column's name may be in the complete question though the member never said it.
    reply = json.dumps(
        {
            "standalone_query": "What is Price (2) of the soil test?",
            "translated_query": "",
            "route": "table_sql",
            "target_doc_ids": ["d1"],
        }
    )
    plan = router.read(reply, "And of the soil test?", [], {"d1": book}, "en")
    assert plan.table and plan.whole and plan.documents == (book.id,)


# Questions


QUESTIONS = [
    (BELOW, BELOW_SQL, ["Matching rows: 2.", "Hedge trimming | Price: 95", "Price: 80"]),
    ("How many services?", 'SELECT COUNT(*) AS "n" FROM "Services"', ["| n: 8 |"]),
    ("Lowest price?", 'SELECT MIN("Price") AS "low" FROM "Services"', ["| low: 80 |"]),
    (
        "What is the most expensive service?",
        'SELECT "Service", "Price" FROM "Services"'
        ' WHERE "Price" = (SELECT MAX("Price") FROM "Services")',
        ["Matching rows: 1.", "| Service: Tree pruning | Price: 310 |"],
    ),
    ("All bookings?", 'SELECT SUM("Booked") AS "all" FROM "Services"', ["| all: 139 |"]),
    (
        "ما هي أغلى الأصناف؟",
        'SELECT "الصنف", "السعر" FROM "المخزون" ORDER BY "السعر" DESC LIMIT 2',
        [
            "Rows given: 2",
            "| الصنف: مقص تقليم | السعر: 45 |\n| الصنف: خرطوم ري | السعر: 38.5 |",
        ],
    ),
    ("كم مجموع الكميات؟", 'SELECT SUM("الكمية") AS "المجموع" FROM "المخزون"', ["المجموع: 524"]),
]


async def test_every_kind_of_question_gets_exact_rows(site):  # noqa: F811
    model = await with_tables(site)
    for question, sql, expected in QUESTIONS:
        model.ask(question, sql)
        reply = await ask(site.boss, site, question)
        assert reply.refusal is None and len(model.told) == 1, question
        for part in expected:
            assert part in model.given.user, question
        # The rule for a result, and room for a list.
        assert TABLE[:60] in model.given.system, question
        assert f"{MAX_LIST_SENTENCES} sentences" in model.given.system, question


def test_the_answer_is_not_told_to_speak_of_matching_rows():
    """The number of rows is for the model. A member asked about services, not rows."""
    told = system_text("en", Reading.TABLE)
    assert "say how many matching rows" not in told
    assert "do not say how many there are" in told
    assert "do not speak of rows, matches or a result" in told


def test_a_list_is_asked_for_with_its_values():
    """Services under a price were given by name only, now and then (F063)."""
    assert "select the columns you use in a condition" in table_sql.SYSTEM
    for reading in (Reading.TABLE, Reading.TABLE_CUT, Reading.TABLE_ALL):
        assert "never the names alone" in system_text("en", reading)


async def test_only_a_list_that_was_cut_is_said_to_have_more(site):  # noqa: F811
    """A complete list of two services was followed by "There are more services" (F060)."""
    model = await with_tables(site, orders=True)
    says_more, says_all = "there are more", "holds every item"
    for question, sql, title, told in (
        (BELOW, BELOW_SQL, WORKBOOK, (False, True)),
        ("List all orders", "SELECT * FROM data", ORDERS_FILE, (True, False)),
        ("The first two orders?", "SELECT * FROM data LIMIT 2", ORDERS_FILE, (False, False)),
        ("How many services?", 'SELECT COUNT(*) AS "n" FROM "Services"', WORKBOOK, (False, False)),
    ):
        model.ask(question, sql, titles=(title,))
        await ask(site.boss, site, question)
        system = model.given.system
        assert (says_more in system, says_all in system) == told, question
        assert TABLE[:60] in system and f"{MAX_LIST_SENTENCES} sentences" in system, question


async def test_a_follow_up_filters_again_and_cites_the_sheet(site, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    model = await with_tables(site)
    model.ask("Which stock items cost less than 30?", 'SELECT "الصنف" FROM "المخزون"')
    first = await ask(site.boss, site, "Which stock items cost less than 30?")
    model.ask(
        "Which stock items cost less than 10?",
        'SELECT "الصنف", "السعر" FROM "المخزون" WHERE "السعر" < 10',
    )
    reply = await ask(site.boss, site, "And less than 10?", first.conversation)
    assert "understood" in reply.kinds
    assert "Matching rows: 1." in model.given.user and "قفازات | السعر: 9" in model.given.user
    assert f'document="{WORKBOOK}" sheet="{STOCK}"' in model.given.user

    [cited] = reply.sentences[0]["citations"]
    assert (cited["title"], cited["sheet"], cited["page_start"]) == (WORKBOOK, STOCK, 2)
    # The same after a reload, and the source opens on the text of that sheet.
    saved = await site.boss.http.get(f"{site.base}/conversations/{reply.conversation}")
    [again] = saved.json()["messages"][-1]["citations"]
    assert (again["sheet"], again["available"]) == (STOCK, True)
    opened = await site.boss.http.get(f"{site.base}/citations/{again['id']}")
    assert opened.status_code == 200 and "قفازات" in opened.text

    counted = await usage(site)
    assert counted["table"] == 2 and counted["route"] == 2 and counted["question"] == 2
    for word in ("SELECT", "السعر", "قفازات", "less than"):
        assert all(word not in r.getMessage() for r in caplog.records if r.name.startswith("app"))
    assert any("outcome=answered tries=1" in r.getMessage() for r in caplog.records)


async def test_two_sheets_are_both_cited(site):  # noqa: F811
    model = await with_tables(site)
    model.pieces = ["There are 8 services and 5 items [1][2]."]
    model.ask(
        "How many services and items?",
        'SELECT (SELECT COUNT(*) FROM "Services") AS "a", (SELECT COUNT(*) FROM "المخزون") AS "b"'
        ' FROM "Services" LIMIT 1',
    )
    reply = await ask(site.boss, site, "How many services and items?")
    assert "| a: 8 | b: 5 |" in model.given.user
    assert [c["sheet"] for c in reply.sentences[0]["citations"]] == [SERVICES, STOCK]


async def test_a_csv_file_is_queried_beyond_what_is_shown(site):  # noqa: F811
    model = await with_tables(site, orders=True)
    model.ask("List all orders", "SELECT * FROM data", titles=(ORDERS_FILE,))
    reply = await ask(site.boss, site, "List all orders")
    assert "Matching rows: 240. Only the first 100 are shown here." in model.given.user
    [cited] = reply.sentences[0]["citations"]
    assert (cited["title"], cited["sheet"]) == (ORDERS_FILE, None)


async def test_a_spoken_question_uses_the_same_rows(site):  # noqa: F811
    await voice_ready(site)
    await upload(site.boss, site.workspace_id, WORKBOOK, workbook())
    await process(site)
    model = site.services.pipeline.answers = Querying(BELOW_SQL)
    model.ask(BELOW, BELOW_SQL)
    events = await listen(await new_turn(site), recording_of(BELOW))
    assert "hedge trimming" in answers(events)[0].text
    assert "Matching rows: 2." in model.given.user
    [passage] = answers(events)[0].citations
    assert (passage.title, passage.sheet) == (WORKBOOK, SERVICES)
    assert _cited(passage)["sheet"] == SERVICES


# When there is no result


async def test_a_failed_query_is_mended_once(site):  # noqa: F811
    model = await with_tables(site)
    model.ask(BELOW, 'SELECT "Prise" FROM "Services"', BELOW_SQL)
    await ask(site.boss, site, BELOW)
    assert len(model.told) == 2 and "Matching rows: 2." in model.given.user
    # SQLite writes the name with or without quotes, depending on its version.
    assert "<error>no such column: Prise</error>" in model.told[1].replace('"', "")
    assert "<failed_query>" in model.told[1]
    assert "<failed_query>" not in model.told[0]


NOT_FOUND = '{"sql": "", "cannot_answer_reason": "there is no such column"}'


NO_RESULT = [
    # Broken twice: no third call.
    (('SELECT "Prise" FROM "Services"',), 2),
    (("SELECT FROM (", 'SELECT * FROM "Nothing"'), 2),
    # Not worth another try.
    (('DELETE FROM "Services"',), 1),
    (("SELECT * FROM sqlite_master",), 1),
    ((NOT_FOUND,), 1),
    (("",), 1),
    ((ProviderError("provider_unreachable"),), 1),
    ((RuntimeError("unexpected"),), 1),
]


async def test_without_a_result_the_sheet_is_read_as_text(site):  # noqa: F811
    model = await with_tables(site)
    for queries, calls in NO_RESULT:
        model.ask(BELOW, *queries)
        reply = await ask(site.boss, site, BELOW)
        assert len(model.told) == calls and reply.refusal is None, queries
        # Like any short document: all of its text, and the rule for that.
        given = model.given
        assert "Matching rows" not in given.user and "Palm care" in given.user, queries
        assert WHOLE[:60] in given.system, queries


async def test_a_question_sent_to_the_wrong_spreadsheet_is_answered_from_the_right_file(
    site,  # noqa: F811
):
    """As it happened: the price of a dish was looked for in a list of garden services (F067)."""
    model = await with_tables(site, (HOURS, "internal"))
    question = "How much is parking at the clinic?"
    model.ask(question, '{"sql": "", "cannot_answer_reason": "no such column"}')
    told = []

    async def stream(request):
        told.append({s.title for s in request.sources})
        yield "Parking costs 5 dollars [1]." if "doc-0.txt" in told[-1] else "NO_ANSWER"

    model.stream = stream
    reply = await ask(site.boss, site, question)
    assert reply.refusal is None and "5 dollars" in reply.sentences[0]["text"]
    assert told[0] == {WORKBOOK} and len(told) == 2


async def test_a_question_on_prices_is_not_drawn_away_by_a_price_column(site):  # noqa: F811
    """As it happened twice, and in 2 of 10 calls of a real model (F068)."""
    model = await with_tables(site, (MENU, "internal"))
    scripted = model.stream

    async def after_the_soup() -> str:
        model.stream = scripted
        model.ask(SOUP, "", titles=("doc-0.txt",), route="chunk_search")
        model.pieces = ["The creamy mushroom soup costs 165 riyals [1]."]
        return (await ask(site.boss, site, SOUP)).conversation

    talk = await after_the_soup()
    asked = "Is there any item below 149?"
    model.ask(asked, BELOW_SQL)
    model.pieces = ["No item costs less than 149 [1]."]
    reply = await ask(site.boss, site, asked, talk)
    assert reply.refusal is None and model.told == [] and len(model.requests) == 1
    assert {s.title for s in model.given.request.sources} == {"doc-0.txt"}
    # The menu does not hold it: the query is made after all, then everything is read.
    for answers_at, calls in ((WORKBOOK, 2), (None, 3)):
        talk = await after_the_soup()
        model.ask(asked, BELOW_SQL)
        told = []

        async def stream(request, told=told, answers_at=answers_at):
            told.append({s.title for s in request.sources})
            yield ANSWER if told[-1] == {answers_at} else "NO_ANSWER"

        model.stream = stream
        reply = await ask(site.boss, site, asked, talk)
        assert told[:2] == [{"doc-0.txt"}, {WORKBOOK}] and len(told) == calls
        assert len(model.told) == 1 and (reply.refusal is None) == (calls == 2)


async def test_a_long_file_read_as_text_is_never_called_complete(site):  # noqa: F811
    await ready(site)
    rows = [("n", "name")] + [(n, "x") for n in range(1100)]
    await upload(site.boss, site.workspace_id, "long.xlsx", workbook(Long=rows))
    await process(site)
    model = site.services.pipeline.answers = Querying("")
    model.ask("Which names?", "", titles=("long.xlsx",))
    await ask(site.boss, site, "Which names?")
    assert model.requests and WHOLE[:60] not in model.given.system
    assert PART[:60] in model.given.system


async def test_a_question_on_other_documents_makes_no_query(site):  # noqa: F811
    model = await with_tables(site, (HOURS, "internal"), orders=True)
    # Two spreadsheets, a document without tables, and none named while there is a choice.
    for titles in ((WORKBOOK, ORDERS_FILE), ("doc-0.txt",), ()):
        model.ask(BELOW, BELOW_SQL, titles=titles)
        await ask(site.boss, site, BELOW)
        assert model.told == [], titles
    model.ask(BELOW, BELOW_SQL, route="chunk_search")
    await ask(site.boss, site, BELOW)
    assert model.told == []


# Who may ask what


async def test_a_member_gets_no_rows_of_a_hidden_sheet(site):  # noqa: F811
    model = await with_tables(site, visibility="admin_only", orders=True)
    member = await site.world.join(site.boss, site.workspace_id, "staff")
    model.ask(BELOW, BELOW_SQL, titles=())
    await ask(member, site, BELOW)
    # The router was not told of it. The orders are the only spreadsheet left, and are asked.
    assert WORKBOOK not in model.asked[-1][1] and SERVICES not in model.asked[-1][1]
    assert model.told and all('name="Services"' not in told for told in model.told)
    assert all("Hedge trimming" not in r.user for r in model.requests)
    model.ask(BELOW, BELOW_SQL)
    await ask(site.boss, site, BELOW)
    assert "Hedge trimming" in model.given.user


async def test_a_file_hidden_or_replaced_while_the_model_writes_is_not_opened(
    site,  # noqa: F811
    monkeypatch,
):
    model = await with_tables(site)
    member = await site.world.join(site.boss, site.workspace_id, "staff")
    opened, real = [], table_sql.run

    async def run(path, *more):
        opened.append(path)
        return await real(path, *more)

    monkeypatch.setattr(table_sql, "run", run)

    async def hidden_meanwhile():
        await set_visibility(site, WORKBOOK, Visibility.ADMIN_ONLY)
        return BELOW_SQL

    model.ask(BELOW, hidden_meanwhile)
    await ask(member, site, BELOW)
    assert len(model.told) == 1 and opened == []
    assert all("Hedge trimming" not in r.user for r in model.requests)


async def test_a_file_hidden_while_the_query_runs_gives_nothing(site, monkeypatch):  # noqa: F811
    model = await with_tables(site)
    member = await site.world.join(site.boss, site.workspace_id, "staff")
    real = table_sql.run

    async def run(*args):
        found = await real(*args)
        await set_visibility(site, WORKBOOK, Visibility.ADMIN_ONLY)
        return found

    monkeypatch.setattr(table_sql, "run", run)
    model.ask(BELOW, BELOW_SQL)
    await ask(member, site, BELOW)
    assert len(model.told) == 1
    assert all("Hedge trimming" not in r.user for r in model.requests)


async def set_visibility(site, title, visibility) -> None:  # noqa: F811
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        await session.execute(
            update(Document).where(Document.title == title).values(visibility=visibility.value)
        )
        await session.commit()


async def test_another_workspace_has_none_of_it(site):  # noqa: F811
    model = await with_tables(site)
    other_id, other = await site.world.workspace(site.operator)
    other_site = SimpleNamespace(
        **{**vars(site), "workspace_id": other_id, "boss": other}
        | {"base": f"/api/workspaces/{other_id}/chat"}
    )
    site.services.pipeline.answers = Querying(BELOW_SQL)
    await ready(other_site, (HOURS, "internal"))
    model.ask(BELOW, BELOW_SQL, titles=())
    site.services.pipeline.answers = model
    await ask(other, other_site, BELOW)
    assert model.told == [] and all("Hedge" not in r.user for r in model.requests)
    assert WORKBOOK not in model.asked[-1][1]


async def test_a_citation_hides_its_sheet_with_the_document(site):  # noqa: F811
    model = await with_tables(site)
    member = await site.world.join(site.boss, site.workspace_id, "staff")
    model.ask(BELOW, BELOW_SQL)
    reply = await ask(member, site, BELOW)
    assert reply.sentences[0]["citations"][0]["sheet"] == SERVICES
    await set_visibility(site, WORKBOOK, Visibility.ADMIN_ONLY)
    saved = await member.http.get(f"{site.base}/conversations/{reply.conversation}")
    [cited] = saved.json()["messages"][-1]["citations"]
    assert (cited["title"], cited["sheet"], cited["available"]) == (None, None, False)


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_a_strict_workspace_sends_no_table_outside(
    site,  # noqa: F811
    looked_up,  # noqa: F811
    provider,
):
    """Real providers and no network. Not even the names of columns may be sent."""
    await with_tables(site)
    await choose(site, provider=provider, paid_tier_confirmed=True)
    await strict(site)
    use_real_providers(site)
    reply = await ask(site.boss, site, BELOW)
    assert reply.refusal == "model_not_allowed" and looked_up == []


async def test_the_query_itself_asks_the_gate(site, looked_up):  # noqa: F811
    """Strict mode switched on after the router was asked: the call that writes the query has its
    own check."""
    model = await with_tables(site)
    await add_key(site, "compatible", "local-model")
    await choose(site, **LOCAL, **NO_CHECK)
    await choose(site, provider="openai")
    model.ask(BELOW, BELOW_SQL)
    use_real_providers(site)
    real = site.services.pipeline.answers

    class Late:
        """The scripted router, and the real provider for everything after it."""

        first = True

        async def model(self, session, chosen):
            if self.first:
                self.first = False
                return model
            return await real.model(session, chosen)

    async def rewrite(system, user, scripted=model.rewrite):
        reply = await scripted(system, user)
        await strict(site)
        return reply

    model.rewrite = rewrite
    site.services.pipeline.answers = Late()
    reply = await ask(site.boss, site, BELOW)
    assert reply.refusal is not None and reply.sentences == [] and looked_up == []


async def test_what_a_sheet_holds_is_saved_with_its_version(site):  # noqa: F811
    await with_tables(site, orders=True)
    async with site.services.database.session(Scope(uuid.UUID(site.workspace_id))) as session:
        found = dict(
            (await session.execute(select(DocumentVersion.kind, DocumentVersion.tables))).all()
        )
    assert [t["sheet"] for t in found["xlsx"]] == [SERVICES, STOCK]
    assert found["csv"][0]["rows"] == 240
