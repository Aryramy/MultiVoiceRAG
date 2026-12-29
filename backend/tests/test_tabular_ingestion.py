"""Excel and CSV files: what is read of them (app.ingestion.tabular), what is refused, and where
their tables are kept. All files are invented (tests.tabular_set). Runs on both databases."""

import io
import json
import sqlite3
import uuid
import zipfile
from contextlib import closing
from datetime import date, datetime

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import func, inspect, select, text

from app.adapters.files import storage_key
from app.db.models import Chunk, Document, DocumentVersion, Page
from app.db.session import Scope
from app.ingestion import inspect_file, sandbox, tabular
from app.ingestion.deletion import request_document_deletion
from app.ingestion.inspect_file import Rejected
from app.rag import table_sql
from tests import samples, tabular_set
from tests.conftest import BACKEND
from tests.ingestion_support import job_and_version, new_workspace, queue_file
from tests.tabular_set import ORDER_ROWS, SERVICE_COLUMNS, SERVICES, STOCK, workbook
from tests.test_migrations import owner_url, run  # noqa: F401 (owner_url is a fixture)


def convert(tmp_path, content: bytes, kind: str = "xlsx"):
    path = tmp_path / f"file.{kind}"
    path.write_bytes(content)
    target = tmp_path / "tables" / "doc.sqlite"
    result = tabular.convert(path, kind, target)
    return result, target


def rows(target, sql: str) -> list[tuple]:
    with closing(sqlite3.connect(target)) as db:
        return db.execute(sql).fetchall()


def sheet(tmp_path, *lines) -> tuple[dict, list[tuple]]:
    """One sheet with these rows: how it is described, and its table."""
    result, target = convert(tmp_path, workbook(Data=list(lines)))
    [found] = result["tables"]
    return found, rows(target, 'SELECT * FROM "Data"') if found["table"] else []


def columns(found: dict) -> list[tuple[str, str]]:
    return [(c["name"], c["type"]) for c in found["columns"]]


# What is read


def test_the_workbook_becomes_one_table_for_each_sheet(tmp_path):
    result, target = convert(tmp_path, workbook())
    services, stock = result["tables"]
    assert (services["sheet"], services["rows"], services["indexed"]) == (SERVICES, 8, 8)
    assert columns(services) == SERVICE_COLUMNS
    assert (stock["sheet"], stock["table"], stock["rows"]) == (STOCK, STOCK, 5)
    assert [c["name"] for c in stock["columns"]] == list(tabular_set.STOCK_HEADER)
    assert len(services["samples"]) == 3 and services["samples"][0][:3] == [
        "007",
        "Lawn mowing",
        "120",
    ]
    # The title stands above the header, and is text only.
    assert tabular_set.TITLE in result["items"][0]["text"]
    assert rows(target, f'SELECT COUNT(*) FROM "{SERVICES}"') == [(8,)]
    # A saved formula result is a number like any other.
    assert rows(target, 'SELECT SUM("القيمة"), MAX("السعر") FROM "المخزون"') == [(9420, 45.0)]
    # Nothing is left beside it.
    assert [p.name for p in target.parent.iterdir()] == ["doc.sqlite"]


def test_numbers_can_be_compared_and_other_cells_do_not_count_as_one(tmp_path):
    _, target = convert(tmp_path, workbook())
    # "149" and "١٧٥" were typed as text.
    prices = [120, 95, 310, 149, 175, None, 80, 260]
    assert [p for (p,) in rows(target, 'SELECT "Price" FROM "Services"')] == prices
    assert rows(target, 'SELECT "Service" FROM "Services" WHERE "Price" > 200') == [
        ("Tree pruning",),
        ("Palm care",),
    ]
    # "N/A" would win MAX in a mixed column.
    assert rows(target, 'SELECT MAX("Price"), MIN("Price"), SUM("Price") FROM "Services"') == [
        (310, 80, 1189)
    ]
    assert rows(target, 'SELECT "Service" FROM "Services" WHERE "Price (text)" = \'N/A\'') == [
        ("Garden design",)
    ]
    # A code keeps its zeros.
    assert rows(target, 'SELECT "Service" FROM "Services" WHERE "Code" = \'007\'') == [
        ("Lawn mowing",)
    ]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("12", 12),
        ("-3.50", -3.5),
        ("0", 0),
        ("0.5", 0.5),
        ("١٢٣", 123),
        ("١٢٫٥", 12.5),
        ("007", None),
        ("1,200", None),
        ("+966", None),
        ("12 kg", None),
        ("$5", None),
        ("1e5", None),
        ("nan", None),
        ("", None),
        ("9" * 30, None),
        ("²", None),
    ],
)
def test_only_plain_numbers_are_numbers(value, expected):
    assert tabular.number(value) == expected


def test_cells_are_read_as_people_see_them():
    read, shown = tabular.read_cell, tabular.shown
    assert read("  a \n b\u0007 ") == "a b" and read("   ") is None and read(True) == "TRUE"
    assert read(5.0) == 5 and read(float("nan")) is None and read(2**70) == str(2**70)
    assert read(datetime(2026, 1, 2)) == ["2026-01-02"] == read(date(2026, 1, 2))
    assert read(datetime(2026, 1, 2, 9, 30)) == ["2026-01-02 09:30:00"]
    assert shown(0.1 + 0.2) == "0.3" and shown(1e20) == "1" + "0" * 20 and shown(None) == ""


def test_the_header_is_the_first_row_with_two_cells(tmp_path):
    blank = [("Prices",), (), (None, "for members"), ("Item", "Price"), ("Rose", 5)]
    found, table = sheet(tmp_path, *blank)
    assert columns(found) == [("Item", "TEXT"), ("Price", "INTEGER")] and table == [("Rose", 5)]
    # Below the tenth row nothing is a header. The text can still be searched.
    late = [(f"note {n}",) for n in range(10)] + [("Item", "Price"), ("Rose", 5)]
    result, _ = convert(tmp_path, workbook(Data=late))
    [found] = result["tables"]
    assert (found["table"], found["columns"]) == (None, []) and table_sql.usable([found]) == []
    assert "Rose 5" in result["items"][0]["text"]


def test_headers_get_names_of_their_own(tmp_path):
    header = ("Price", "price", None, 'The "best" | <b>', "x" * 300, None, "Price (2)")
    found, table = sheet(tmp_path, header, (1, 2, 3, 4, 5, None, 6, 7))
    names = [name for name, _ in columns(found)]
    assert names[:4] == ["Price", "price (2)", "column_3", "The 'best' / ‹b›"]
    # An empty column without a name is left out, and a value right of the header is not lost.
    assert names[4:] == ["x" * 100, "Price (2) (2)", "column_8"]
    assert table == [(1, 2, 3, 4, 5, 6, 7)]
    assert len({n.casefold() for n in names}) == len(names)


def test_a_column_is_what_most_of_its_cells_are(tmp_path):
    lines = [
        ("mostly numbers", "mostly text", "dates", "codes", "empty"),
        (1, "a", date(2026, 1, 31), "001", None),
        (2.5, "b", date(2025, 12, 1), "20", None),
        ("?", 3, None, "30", None),
    ]
    found, table = sheet(tmp_path, *lines)
    assert columns(found) == [
        ("mostly numbers", "REAL"),
        ("mostly numbers (text)", "TEXT"),
        ("mostly text", "TEXT"),
        ("dates", "DATE"),
        ("codes", "TEXT"),
        ("empty", "TEXT"),
    ]
    assert table[0] == (1.0, None, "a", "2026-01-31", "001", None)
    assert table[2] == (None, "?", "3", None, "30", None)


def test_sheet_names_cannot_collide_with_each_other_or_with_sqlite(tmp_path):
    lines = [("a", "b"), (1, 2)]
    result, target = convert(
        tmp_path, workbook(**{"sqlite_master": lines, "Drop'; --": lines, "Empty": []})
    )
    assert [t["table"] for t in result["tables"]] == ["sheet_sqlite_master", "Drop'; --"]
    assert rows(target, 'SELECT * FROM "Drop\'; --"') == [(1, 2)]


@pytest.mark.parametrize(
    ("delimiter", "encoding"),
    [(",", "utf-8"), (";", "utf-8-sig"), ("\t", "utf-16"), ("|", "utf-8")],
)
def test_a_csv_file_is_one_table(tmp_path, delimiter, encoding):
    result, target = convert(tmp_path, tabular_set.orders(delimiter, encoding), "csv")
    [found] = result["tables"]
    assert (found["sheet"], found["table"], found["rows"]) == (None, "data", 240)
    assert [c["name"] for c in found["columns"]] == list(tabular_set.ORDER_HEADER)
    assert [c["type"] for c in found["columns"]] == [
        "INTEGER",
        "TEXT",
        "TEXT",
        "INTEGER",
        "REAL",
        "TEXT",
    ]
    assert rows(target, "SELECT * FROM data") == [tuple(row) for row in ORDER_ROWS]


def test_a_decimal_comma_does_not_hide_the_semicolon(tmp_path):
    result, _ = convert(tmp_path, b"a;b\n1,5;2,5\n3,5;4,5\n", "csv")
    assert columns(result["tables"][0]) == [("a", "TEXT"), ("b", "TEXT")]


def test_only_the_first_rows_become_text_and_every_sheet_gets_some(tmp_path):
    long = [("n", "name")] + [(n, f"row {n}") for n in range(1500)]
    short = [("n", "name")] + [(n, f"small {n}") for n in range(40)]
    result, target = convert(tmp_path, workbook(Long=long, Short=short))
    assert [(t["rows"], t["indexed"]) for t in result["tables"]] == [(1500, 960), (40, 40)]
    assert rows(target, 'SELECT COUNT(*), MAX("n") FROM "Long"') == [(1500, 1499)]
    text_of_all = "\n".join(item["text"] for item in result["items"])
    assert "row 959 " in text_of_all and "row 960 " not in text_of_all
    assert "small 39 " in text_of_all
    assert not table_sql.complete(result["tables"]) and table_sql.complete(result["tables"][1:])
    # Each page belongs to one sheet, and is not much longer than others.
    pages = [(t["first_page"], t["last_page"]) for t in result["tables"]]
    assert pages[0][0] == 1 and pages[1][0] == pages[0][1] + 1
    assert pages[1][1] == len(result["items"]) == result["pages"]
    assert max(len(item["text"]) for item in result["items"]) < 1.2 * tabular.PAGE_CHARS


# What is refused


def without(name: str):
    return lambda found, data: None if found == name else data


def add(content: bytes, name: str, data: bytes) -> bytes:
    made = io.BytesIO(content)
    with zipfile.ZipFile(made, "a", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, data)
    return made.getvalue()


def poisoned(content: bytes, part: bytes) -> bytes:
    """The first sheet replaced."""
    return tabular_set.change(
        content, lambda name, data: part if name == "xl/worksheets/sheet1.xml" else data
    )


BAD = {
    "no zip": (lambda: b"plain text", "file_type_mismatch"),
    "a Word file": (samples.docx, "file_type_mismatch"),
    "no workbook in it": (
        lambda: tabular_set.change(workbook(), without("xl/workbook.xml")),
        "file_type_mismatch",
    ),
    "macros": (lambda: add(workbook(), "xl/vbaProject.bin", b"x"), "xlsx_macros"),
    "a zip bomb": (lambda: add(workbook(), "xl/a.bin", b"\0" * 20_000_000), "archive_unsafe"),
    "a path out of its folder": (lambda: add(workbook(), "../../evil.xml", b"<a/>"), "archive_un"),
    "local files": (lambda: poisoned(workbook(), samples.XXE), "xlsx_unsafe_xml"),
    "an entity bomb": (lambda: poisoned(workbook(), samples.entity_bomb()), "xlsx_unsafe_xml"),
    "broken xml": (lambda: poisoned(workbook(), b"<worksheet><c>"), "file_damaged"),
    "cut off": (lambda: workbook()[:-40], "file_damaged"),
}


@pytest.mark.parametrize("name", BAD)
def test_a_bad_workbook_is_refused_by_both_steps(tmp_path, name):
    make, code = BAD[name]
    path = tmp_path / "bad.xlsx"
    path.write_bytes(make())
    with pytest.raises(Rejected, match=code):
        inspect_file.check_xlsx(path)
    with pytest.raises(Rejected, match=code):
        tabular.convert(path, "xlsx", tmp_path / "out.sqlite")
    assert [p.name for p in tmp_path.iterdir()] == ["bad.xlsx"]


SHEET = '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
ROW = '<row r="1"><c r="A1"{}</c></row></sheetData></worksheet>'


@pytest.mark.parametrize(
    ("cell", "fine"),
    [
        ("><f>1+1</f>", False),
        ("><f>1+1</f><v/>", False),
        ("><f>1+1</f><v></v>", False),
        ("><f>1+1</f><v>2</v>", True),
        # Excel's own way to save an empty text.
        (' t="str"><f>""</f><v></v>', True),
        (' t="e"><f>1/0</f><v>#DIV/0!</v>', True),
        ("><v>2</v>", True),
        (">", True),
    ],
)
def test_a_formula_needs_its_saved_result(tmp_path, cell, fine):
    path = tmp_path / "f.xlsx"
    path.write_bytes(poisoned(workbook(), (SHEET + ROW.format(cell)).encode()))
    if fine:
        inspect_file.check_xlsx(path)
        return
    with pytest.raises(Rejected, match="xlsx_formulas_not_saved"):
        inspect_file.check_xlsx(path)


async def test_the_sandbox_says_why_and_gives_an_empty_file_no_table(tmp_path):
    async def out(module: str, content: bytes, kind: str, *more: str) -> dict:
        path = tmp_path / f"f.{kind}"
        path.write_bytes(content)
        arguments = ["-m", f"app.ingestion.{module}", str(path), kind, *more, "512", "60"]
        return json.loads(await sandbox.run(arguments, 60, 512))

    unsaved, target = workbook(saved=False), str(tmp_path / "t.sqlite")
    assert await out("inspect_file", unsaved, "xlsx") == {"error": "xlsx_formulas_not_saved"}
    assert await out("tabular", unsaved, "xlsx", target) == {"error": "xlsx_formulas_not_saved"}
    assert await out("inspect_file", tabular_set.orders(), "csv") == {"pages": None}
    assert (await out("tabular", tabular_set.orders(), "csv", target))["tables"][0]["rows"] == 240
    empty = workbook(Nothing=[])
    assert await out("tabular", empty, "xlsx", target) == {"error": "file_empty"}


# Through the worker


async def versions(ingestion, workspace_id) -> list[DocumentVersion]:
    async with ingestion.database.session(Scope(workspace_id)) as session:
        return list(await session.scalars(select(DocumentVersion)))


def table_file(ingestion, workspace_id, version_id):
    return ingestion.files.tables_path(storage_key(workspace_id, version_id))


async def test_each_version_has_a_file_of_its_own_until_it_is_replaced_or_deleted(ingestion):
    workspace_id = await new_workspace(ingestion.database)

    async def add_file(content, kind, document_id=None):
        return await queue_file(
            ingestion.database,
            ingestion.files,
            workspace_id,
            content,
            kind,
            document_id=document_id,
        )

    document_id, first = await add_file(workbook(), "xlsx")
    _, other = await add_file(tabular_set.orders(), "csv")
    while await ingestion.worker.run_workspace(workspace_id):
        pass
    old, kept = (table_file(ingestion, workspace_id, v) for v in (first, other))
    data = ingestion.settings.data_dir
    assert old.is_file() and kept.is_file() and old != kept
    assert old.relative_to(data / "documents" / "tables").parts == (
        str(workspace_id),
        f"doc_{first}.sqlite",
    )
    _, version = await job_and_version(ingestion.database, workspace_id, first)
    assert version.state == "searchable" and [t["sheet"] for t in version.tables] == [
        SERVICES,
        STOCK,
    ]
    async with ingestion.database.session(Scope(workspace_id)) as session:
        passages = list(await session.scalars(select(Chunk).where(Chunk.version_id == first)))
    assert any("Palm care" in c.text for c in passages)
    assert any("بذور عشب" in c.text and c.page_start == 2 for c in passages)

    # The old version answers until the new one is ready. Then its file goes.
    _, second = await add_file(workbook(Prices=[("a", "b"), (1, 2)]), "xlsx", document_id)
    assert old.is_file()
    assert await ingestion.worker.run_workspace(workspace_id)
    new = table_file(ingestion, workspace_id, second)
    assert old.is_file() and new.is_file()
    await ingestion.worker.deleter.run_workspace(workspace_id)
    assert not old.exists() and new.is_file() and kept.is_file()

    async with ingestion.database.session(Scope(workspace_id)) as session:
        document = await session.scalar(select(Document).where(Document.id == document_id))
        await request_document_deletion(session, document, None)
        await session.commit()
    # What a crash can leave goes with it.
    left = new.with_name(new.name + ".raw")
    left.write_bytes(b"x")
    await ingestion.worker.deleter.run_workspace(workspace_id)
    assert not new.exists() and not left.exists() and kept.is_file()
    assert [v.id for v in await versions(ingestion, workspace_id)] == [other]


async def test_a_crash_in_the_middle_repeats_without_doubling(ingestion):
    workspace_id = await new_workspace(ingestion.database)
    _, version_id = await queue_file(
        ingestion.database, ingestion.files, workspace_id, tabular_set.orders(), "csv"
    )
    # Stops after one batch of two pages, as a crash would.
    assert await ingestion.worker.run_workspace(workspace_id, max_batches=1)
    async with ingestion.database.session(Scope(workspace_id)) as session:
        await session.execute(
            text("UPDATE ingestion_jobs SET lease_expires_at = '2020-01-01 00:00:00+00:00'")
            if ingestion.database.engine.dialect.name == "sqlite"
            else text("UPDATE ingestion_jobs SET lease_expires_at = '2020-01-01'")
        )
        await session.commit()
    assert await ingestion.worker.run_workspace(workspace_id)
    _, version = await job_and_version(ingestion.database, workspace_id, version_id)
    assert version.state == "searchable" and version.tables[0]["rows"] == 240
    async with ingestion.database.session(Scope(workspace_id)) as session:
        pages = await session.scalar(
            select(func.count()).select_from(Page).where(Page.version_id == version_id)
        )
    assert pages == version.page_count > 2
    target = table_file(ingestion, workspace_id, version_id)
    assert rows(target, "SELECT COUNT(*) FROM data") == [(240,)]


async def test_a_workbook_without_saved_results_is_refused_at_the_upload(world):
    workspace_id, boss = await world.workspace(await world.operator())
    base = f"/api/workspaces/{workspace_id}/documents"
    made = await boss.http.post(
        base, json={"file_name": "stock.xlsx", "visibility": "internal", "no_patient_data": True}
    )
    path = f"{base}/{made.json()['document_id']}/versions/{made.json()['version_id']}/file"
    answer = await boss.http.put(path, content=workbook(saved=False))
    assert (answer.status_code, answer.json()["detail"]) == (422, "xlsx_formulas_not_saved")
    old = await boss.http.post(
        base, json={"file_name": "old.xlsm", "visibility": "internal", "no_patient_data": True}
    )
    assert (old.status_code, old.json()["detail"]) == (422, "file_type_not_supported")


# The migration


def test_the_migration_keeps_rows_checks_and_indexes(owner_url):  # noqa: F811
    config = Config(BACKEND / "alembic.ini")
    ids = {name: uuid.uuid4() for name in ("workspace", "document", "version", "page")}
    sqlite = owner_url.startswith("sqlite")
    values = {k: str(v) if sqlite else v for k, v in ids.items()}
    now = "CURRENT_TIMESTAMP"

    def scoped(connection):
        if not sqlite:
            connection.execute(
                text(
                    "SELECT set_config('app.workspace_id', :w, true),"
                    " set_config('app.operator', 'on', true)"
                ),
                {"w": str(ids["workspace"])},
            )

    def described(connection):
        found = inspect(connection)
        checks = sorted(c["name"] for c in found.get_check_constraints("document_versions"))
        # The rule of the partial index is an object: its text counts.
        indexes = {
            (i["name"], bool(i["unique"]), " ".join(map(str, i["dialect_options"].values())))
            for i in found.get_indexes("document_versions")
        }
        keys = {
            (f["referred_table"], *f["constrained_columns"])
            for f in found.get_foreign_keys("document_versions")
        }
        pointing = {f["referred_table"] for f in found.get_foreign_keys("pages")}
        unique = {
            tuple(u["column_names"]) for u in found.get_unique_constraints("document_versions")
        }
        return checks, indexes, keys, pointing, unique

    def count(connection):
        scoped(connection)
        return connection.execute(
            text(
                "SELECT v.kind, count(*) FROM pages p JOIN document_versions v"
                " ON v.id = p.version_id WHERE v.id = :version GROUP BY v.kind"
            ),
            values,
        ).all()

    def add_rows(connection):
        scoped(connection)
        for statement in (
            "INSERT INTO workspaces (id, name, strict_local_only, ocr_pages_per_month,"
            f" created_at) VALUES (:workspace, 'm', false, 1, {now})",
            "INSERT INTO documents (id, workspace_id, title, visibility, created_at)"
            f" VALUES (:document, :workspace, 'm', 'internal', {now})",
            "INSERT INTO document_versions (id, workspace_id, document_id, kind, state,"
            f" upload_expires_at, created_at) VALUES (:version, :workspace, :document, 'pdf',"
            f" 'processing', {now}, {now})",
            "INSERT INTO pages (id, workspace_id, version_id, page_number, source, text,"
            " content_hash) VALUES (:page, :workspace, :version, 1, 'text', 'kept', 'x')",
        ):
            connection.execute(text(statement), values)

    def make_xlsx(connection):
        scoped(connection)
        connection.execute(
            text("UPDATE document_versions SET kind = 'xlsx' WHERE id = :version"), values
        )

    def remove(connection):
        scoped(connection)
        for table, key in (
            ("pages", "page"),
            ("document_versions", "version"),
            ("documents", "document"),
        ):
            connection.execute(text(f"DELETE FROM {table} WHERE id = :{key}"), values)

    try:
        command.upgrade(config, "0012")
        command.downgrade(config, "0011")
        before = run(owner_url, described)
        run(owner_url, add_rows)
        command.upgrade(config, "0012")
        assert run(owner_url, count) == [("pdf", 1)]
        after = run(owner_url, described)
        assert after == before and len(after[0]) == 3
        run(owner_url, make_xlsx)
        # Down with a spreadsheet there: its text stays.
        command.downgrade(config, "0011")
        assert run(owner_url, count) == [("txt", 1)]
        with pytest.raises(Exception, match="(?i)check"):
            run(owner_url, make_xlsx)
    finally:
        command.upgrade(config, "head")
    assert run(owner_url, count) == [("txt", 1)]
    run(owner_url, remove)
