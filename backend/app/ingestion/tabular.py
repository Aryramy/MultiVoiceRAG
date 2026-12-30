"""Reads an Excel or CSV file into tables that can be queried, and into text that can be searched.
Runs only inside the sandbox:

python -m app.ingestion.tabular PATH KIND TARGET MEMORY_MB SECONDS

Writes a SQLite file of its own for this document version to TARGET, with one table for each sheet,
and prints {"pages": total, "items": [{"number", "text", "images"}], "tables": [...]} or
{"error": code}. "tables" describes every sheet: its name, columns with their types, number of rows,
three sample rows and the pages its text is on.

The first of the first ten rows with two filled cells names the columns. Nothing here reads the
words: a column holds numbers when most of its filled cells are numbers. Its other cells, such as
"N/A", go to a column beside it, because SQLite sorts any text above every number. A column with a
number that starts with 0 holds codes and stays text.

Only the first rows are written as text (INDEXED_ROWS). A query reads all of them.
"""

import csv
import json
import os
import re
import sqlite3
import sys
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path

from app.ingestion import tables
from app.ingestion.inspect_file import MAX_PAGES, Rejected, check_xlsx
from app.ingestion.sandbox import limit_self

KINDS = ("xlsx", "csv")
HEADER_WITHIN = 10
# Rows of a document written as text for the search, shared by its sheets.
INDEXED_ROWS = 1000
PAGE_CHARS = 4000
SAMPLES = 3
SAMPLE_CHARS = 80
NAME_CHARS = 100
# A wider sheet is only searched as text.
MAX_COLUMNS = 200
MAX_CELL_CHARS = 1_000_000
CSV_TABLE = "data"
DELIMITERS = ",;\t|"
NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")
CODE = re.compile(r"0[0-9]+")
BIGGEST = 2**63 - 1

# None, a number, a text, or a date as a list that holds its text.
Cell = int | float | str | list | None


@dataclass
class Seen:
    """What the filled cells of a column are."""

    whole: int = 0
    real: int = 0
    dates: int = 0
    texts: int = 0
    codes: int = 0

    def add(self, cell: Cell) -> None:
        if cell is None:
            return
        if isinstance(cell, list):
            self.dates += 1
            return
        value = number(cell) if isinstance(cell, str) else cell
        if value is None:
            self.texts += 1
            self.codes += CODE.fullmatch(western(cell)) is not None
        elif isinstance(value, int):
            self.whole += 1
        else:
            self.real += 1

    @property
    def filled(self) -> int:
        return self.whole + self.real + self.dates + self.texts

    @property
    def type(self) -> str:
        numbers = self.whole + self.real
        if self.filled and self.dates == self.filled:
            return "DATE"
        if self.codes or numbers * 2 <= self.filled:
            return "TEXT"
        return "REAL" if self.real else "INTEGER"


@dataclass
class Sheet:
    name: str | None
    # None: no row names columns, so there is only text.
    header: list[Cell] | None = None
    # Lines above the header, or all of them when there is none.
    lines: list[str] = field(default_factory=list)
    seen: list[Seen] = field(default_factory=list)
    rows: int = 0


# Cells


def western(text: str) -> str:
    """Digits of any script as 0 to 9, with the Arabic decimal sign as a point."""
    if text.isascii():
        return text
    return "".join(str(unicodedata.decimal(c, c)) for c in text).replace("٫", ".")


def number(text: str) -> int | float | None:
    """The value of a plain number. Anything that leaves a doubt, such as "1,200", stays text."""
    text = western(text)
    if not NUMBER.fullmatch(text):
        return None
    if "." in text:
        return float(text)
    value = int(text) if len(text) <= 20 else BIGGEST + 1
    return value if -BIGGEST <= value <= BIGGEST else None


def read_cell(value: object) -> Cell:
    if value is None:
        return None
    if isinstance(value, bool):
        return str(value).upper()
    if isinstance(value, int):
        return value if -BIGGEST <= value <= BIGGEST else str(value)
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return int(value) if value.is_integer() and abs(value) < 2**53 else value
    if isinstance(value, datetime):
        midnight = value.time() == time()
        return [value.date().isoformat() if midnight else value.isoformat(" ", "seconds")]
    if isinstance(value, date):
        return [value.isoformat()]
    visible = "".join(c for c in str(value) if c.isspace() or unicodedata.category(c) != "Cc")
    return " ".join(visible.split()) or None


def shown(cell: Cell) -> str:
    """As people write it: 0.1 + 0.2 is 0.3."""
    if cell is None:
        return ""
    if isinstance(cell, list):
        return cell[0]
    if isinstance(cell, float):
        text = f"{cell:.15g}"
        return f"{cell:.0f}" if "e+" in text else text
    return str(cell)


# Names


def name_of(text: str) -> str:
    """A sheet or column name that can stand between double quotes and in a prompt, and that reads
    the same there. Invisible direction marks go: nobody could tell why a name does not match."""
    found = "".join(c for c in text if unicodedata.category(c) != "Cf")
    for old, new in (('"', "'"), ("|", "/"), ("<", "‹"), (">", "›")):
        found = found.replace(old, new)
    return " ".join(found.split())[:NAME_CHARS].strip()


def unlike(name: str, taken: set[str]) -> str:
    """The name, or with a number behind it: SQLite does not tell "Price" from "price"."""
    found, count = name, 1
    while found.casefold() in taken:
        count += 1
        found = f"{name} ({count})"
    taken.add(found.casefold())
    return found


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


# Rows of a file

Source = tuple[str | None, Callable[[], Iterable[Iterable[object]]]]


def csv_rows(path: Path) -> Iterator[list[str]]:
    with path.open("rb") as file:
        utf16 = file.read(2) in (b"\xff\xfe", b"\xfe\xff")
    csv.field_size_limit(MAX_CELL_CHARS)
    encoding = "utf-16" if utf16 else "utf-8-sig"
    try:
        with path.open(encoding=encoding, errors="strict", newline="") as file:
            yield from csv.reader(file, delimiter=_delimiter(path, encoding))
    except UnicodeDecodeError:
        raise Rejected("text_encoding") from None
    except csv.Error:
        raise Rejected("file_damaged") from None


def _delimiter(path: Path, encoding: str) -> str:
    """The sign that cuts the first rows into the same number of cells most often."""

    def score(sign: str) -> tuple[int, int]:
        with path.open(encoding=encoding, newline="") as file:
            widths = [
                len(row)
                for row, _ in zip(csv.reader(file, delimiter=sign), range(20), strict=False)
            ]
        wide = [w for w in widths if w > 1]
        usual = max(wide, key=wide.count, default=0)
        return wide.count(usual), usual

    return max(DELIMITERS, key=score)


def _stage(raw: sqlite3.Connection, index: int, name: str | None, rows: Iterable) -> Sheet:
    """Keeps the rows below the header as they are, and notes what each column holds."""
    sheet = Sheet(name)
    raw.execute(f"CREATE TABLE raw_{index} (cells TEXT)")

    def kept() -> Iterator[tuple[str]]:
        for place, values in enumerate(rows):
            cells = [read_cell(value) for value in values]
            while cells and cells[-1] is None:
                cells.pop()
            if not cells:
                continue
            if sheet.header is None:
                filled = [cell for cell in cells if cell is not None]
                if place < HEADER_WITHIN and len(filled) > 1:
                    sheet.header = cells
                elif len(sheet.lines) < INDEXED_ROWS:
                    sheet.lines.append(" ".join(shown(cell) for cell in filled))
                else:
                    sheet.rows += 1
                continue
            while len(sheet.seen) < len(cells):
                sheet.seen.append(Seen())
            for seen, cell in zip(sheet.seen, cells, strict=False):
                seen.add(cell)
            sheet.rows += 1
            yield (json.dumps(cells, ensure_ascii=False),)

    raw.executemany(f"INSERT INTO raw_{index} VALUES (?)", kept())  # noqa: S608 - our own number
    if sheet.header is not None:
        sheet.seen += [Seen() for _ in range(len(sheet.header) - len(sheet.seen))]
    return sheet


def _rows(raw: sqlite3.Connection, index: int) -> Iterator[list[Cell]]:
    query = f"SELECT cells FROM raw_{index} ORDER BY rowid"  # noqa: S608 - our own number
    for (cells,) in raw.execute(query):
        yield json.loads(cells)


# Tables


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    place: int
    # The cells of a column of numbers that are none.
    rest: bool = False

    def value(self, cells: list[Cell]) -> int | float | str | None:
        cell = cells[self.place] if self.place < len(cells) else None
        if cell is None:
            return None
        if self.type in ("INTEGER", "REAL") or self.rest:
            value = number(cell) if isinstance(cell, str) else cell
            is_number = isinstance(value, int | float)
            if self.rest:
                return None if is_number else shown(cell)
            return value if is_number else None
        return shown(cell)


def _columns(sheet: Sheet) -> list[Column]:
    places = [
        (place, name_of(shown(sheet.header[place])) if place < len(sheet.header) else "")
        for place in range(len(sheet.seen))
    ]
    places = [(p, name or f"column_{p + 1}") for p, name in places if name or sheet.seen[p].filled]
    taken: set[str] = set()
    named = [(p, unlike(name, taken)) for p, name in places]
    columns = []
    for place, name in named:
        seen = sheet.seen[place]
        columns.append(Column(name, seen.type, place))
        if seen.type in ("INTEGER", "REAL") and seen.texts + seen.dates:
            columns.append(Column(unlike(f"{name} (text)", taken), "TEXT", place, rest=True))
    return columns


def _write_table(
    db: sqlite3.Connection, name: str, columns: list[Column], rows: Iterable[list[Cell]]
) -> None:
    # Dates are text that sorts by time. SQLite would read "DATE" as a number type.
    kinds = {"DATE": "TEXT"}
    fields = ", ".join(f"{quoted(c.name)} {kinds.get(c.type, c.type)}" for c in columns)
    db.execute(f"CREATE TABLE {quoted(name)} ({fields})")
    marks = ", ".join("?" * len(columns))
    db.executemany(
        f"INSERT INTO {quoted(name)} VALUES ({marks})",  # noqa: S608 - a quoted name
        ([c.value(cells) for c in columns] for cells in rows),
    )


# Text for the search


def _shares(sheets: list[Sheet]) -> list[int]:
    """How many rows of each sheet are written as text. Small sheets first, so that a long one
    leaves room for them."""
    left, shares = INDEXED_ROWS, [0] * len(sheets)
    order = sorted(range(len(sheets)), key=lambda n: sheets[n].rows)
    for done, n in enumerate(order):
        shares[n] = min(sheets[n].rows, left // (len(order) - done))
        left -= shares[n]
    return shares


def _pages(sheet: Sheet, columns: list[Column], rows: list[list[Cell]]) -> list[str]:
    title = tables.clean(sheet.name or "")
    blocks = []
    if sheet.lines:
        blocks.append("\n".join([title, *sheet.lines] if title else sheet.lines))
    if columns:
        columns = [c for c in columns if not c.rest]
        head = tables.Head(title, tuple(c.name for c in columns))
        cells = tuple(range(len(columns)))
        lines = [
            tables.Row(
                tuple(
                    tables.clean(shown(row[c.place]) if c.place < len(row) else "") for c in columns
                ),
                cells,
            )
            for row in rows
        ]
        blocks += tables.write(head, lines) or [
            "\n".join([*([title] if title else []), f"| {' | '.join(head.labels)} |"])
        ]
    pages = [""]
    for block in blocks:
        if pages[-1] and len(pages[-1]) + len(block) > PAGE_CHARS:
            pages.append("")
        pages[-1] += f"{block}\n\n"
    return pages


# A file


def convert(path: Path, kind: str, target: Path) -> dict:
    """What `main` prints. Raises Rejected."""
    target.parent.mkdir(parents=True, exist_ok=True)
    # Beside the target: the sandbox has no other folder it may surely write to.
    raw_path, new_path = (target.with_name(target.name + end) for end in (".raw", ".new"))
    try:
        for left in (raw_path, new_path):
            left.unlink(missing_ok=True)
        with closing(_open(raw_path)) as raw, closing(_open(new_path)) as db:
            result = _convert(path, kind, raw, db)
            db.commit()
        # In one step, so nobody finds half a file.
        os.replace(new_path, target)
        return result
    finally:
        for left in (raw_path, new_path):
            left.unlink(missing_ok=True)


def _open(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    # A crash repeats the whole file, so nothing has to survive one.
    db.execute("PRAGMA journal_mode=OFF")
    db.execute("PRAGMA synchronous=OFF")
    return db


def _read_sheets(path: Path, kind: str, raw: sqlite3.Connection) -> list[Sheet]:
    if kind == "csv":
        return [_stage(raw, 0, None, csv_rows(path))]
    check_xlsx(path)
    from openpyxl import load_workbook

    try:
        # An open file: openpyxl refuses a path that does not end in .xlsx, and stored files have no
        # ending.
        with (
            path.open("rb") as file,
            closing(load_workbook(file, read_only=True, data_only=True, keep_links=False)) as book,
        ):
            found = []
            for index, page in enumerate(book.worksheets):
                # The size a file states of itself can be wrong, and rows would be missing.
                page.reset_dimensions()
                found.append(_stage(raw, index, page.title, page.iter_rows(values_only=True)))
            return found
    except (MemoryError, sqlite3.Error):
        raise
    except Exception:
        # A damaged workbook fails in many ways.
        raise Rejected("file_damaged") from None


def _convert(path: Path, kind: str, raw: sqlite3.Connection, db: sqlite3.Connection) -> dict:
    sheets = _read_sheets(path, kind, raw)
    shares = _shares(sheets)
    items: list[dict] = []
    described: list[dict] = []
    taken: set[str] = set()
    for index, sheet in enumerate(sheets):
        if sheet.header is None and not sheet.lines:
            continue
        columns = _columns(sheet) if sheet.header is not None else []
        entry: dict = {
            "sheet": sheet.name,
            "table": None,
            "rows": sheet.rows,
            "indexed": shares[index] if sheet.header is not None else 0,
            "columns": [],
            "samples": [],
        }
        first = [row for row, _ in zip(_rows(raw, index), range(shares[index]), strict=False)]
        if columns and len(columns) <= MAX_COLUMNS:
            name = name_of(sheet.name or CSV_TABLE) or f"sheet_{index + 1}"
            if name.casefold().startswith("sqlite_"):
                name = f"sheet_{name}"
            name = unlike(name, taken)
            _write_table(db, name, columns, _rows(raw, index))
            entry["table"] = name
            entry["columns"] = [{"name": c.name, "type": c.type} for c in columns]
            entry["samples"] = [
                [shown(c.value(row))[:SAMPLE_CHARS] for c in columns] for row in first[:SAMPLES]
            ]
        pages = _pages(sheet, columns, first)
        entry["first_page"], entry["last_page"] = len(items) + 1, len(items) + len(pages)
        items += [
            {"number": len(items) + n, "text": text, "images": False}
            for n, text in enumerate(pages, start=1)
        ]
        if len(items) > MAX_PAGES:
            raise Rejected("too_many_pages")
        described.append(entry)
    if not items:
        raise Rejected("file_empty")
    return {"pages": len(items), "items": items, "tables": described}


def main() -> None:
    path, kind, target, memory_mb, seconds = sys.argv[1:]
    limit_self(int(memory_mb), int(seconds))
    if kind not in KINDS:
        raise SystemExit(2)
    try:
        result = convert(Path(path), kind, Path(target))
    except Rejected as error:
        result = {"error": str(error)}
    sys.stdout.write(json.dumps(result))


if __name__ == "__main__":
    main()
