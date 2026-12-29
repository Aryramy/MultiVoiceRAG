"""One invented garden supplier: a workbook in English and Arabic, and a CSV file with its orders.
Everything is made up, and made here, so no spreadsheet is committed.

The workbook has what real ones have: a title above the header, a blank and a repeated header, a
code that starts with 0, a cell that says "N/A" among numbers, numbers written as text, in Arabic
digits too, and formulas with their saved results. The CSV file has more rows than one answer may be
given (app.rag.table_sql).
"""

import csv
import io
import re
import zipfile
from datetime import date, timedelta

from openpyxl import Workbook

WORKBOOK, ORDERS_FILE = "sidra-garden.xlsx", "sidra-orders.csv"
SERVICES, STOCK = "Services", "المخزون"
TITLE = "Sidra Garden Supplies, price list 2026"

# Code, service, price, member price, a column without a header, booked, from.
SERVICE_ROWS = [
    ("007", "Lawn mowing", 120, 110.5, None, 34, date(2026, 1, 5)),
    ("012", "Hedge trimming", 95, 90, "by hand", 21, date(2026, 1, 12)),
    ("031", "Tree pruning", 310, 285, None, 8, date(2026, 2, 2)),
    ("044", "Irrigation check", "149", 140, None, 17, date(2026, 2, 9)),
    ("058", "Soil test", "١٧٥", 160, "two samples", 5, date(2026, 3, 1)),
    ("063", "Garden design", "N/A", "N/A", "on request", 3, date(2026, 3, 15)),
    ("070", "Leaf clearing", 80, 72.25, None, 40, date(2026, 4, 6)),
    ("081", "Palm care", 260, 240, None, 11, date(2026, 4, 20)),
]
SERVICE_HEADER = ("Code", "Service", "Price", "Price", None, "Booked", "From")
SERVICE_COLUMNS = [
    ("Code", "TEXT"),
    ("Service", "TEXT"),
    ("Price", "INTEGER"),
    ("Price (text)", "TEXT"),
    ("Price (2)", "REAL"),
    ("Price (2) (text)", "TEXT"),
    ("column_5", "TEXT"),
    ("Booked", "INTEGER"),
    ("From", "DATE"),
]
# Item, quantity, price. The value is a formula.
STOCK_ROWS = [
    ("مقص تقليم", 24, 45),
    ("خرطوم ري", 60, 38.5),
    ("تربة زراعية", 150, 12),
    ("بذور عشب", 90, 27),
    ("قفازات", 200, 9),
]
STOCK_HEADER = ("الصنف", "الكمية", "السعر", "القيمة")

CITIES = ("Doha", "Al Wakrah", "الخور", "الريان")
ITEMS = ("Pruning shears", "Garden hose", "بذور عشب", "قفازات")
ORDER_HEADER = ("Order", "City المدينة", "Item", "Quantity", "Amount", "Date")
ORDER_ROWS = [
    (
        n,
        CITIES[n % 4],
        ITEMS[(n // 3) % 4],
        n % 9 + 1,
        round((n * 37 % 400) + 0.25 * (n % 4), 2),
        (date(2026, 1, 1) + timedelta(days=n)).isoformat(),
    )
    for n in range(1, 241)
]


def workbook(saved: bool = True, **sheets: list[tuple]) -> bytes:
    """`saved`: the formulas have the results Excel saves. openpyxl writes none, as other programs
    that make workbooks do. `sheets`: other ones in place of the invented ones."""
    book = Workbook()
    book.remove(book.active)
    results = []
    if not sheets:
        page = book.create_sheet(SERVICES)
        for row in [(TITLE,), (), SERVICE_HEADER, *SERVICE_ROWS]:
            page.append(row)
        page = book.create_sheet(STOCK)
        page.append(STOCK_HEADER)
        for n, (item, quantity, price) in enumerate(STOCK_ROWS, start=2):
            page.append((item, quantity, price, f"=B{n}*C{n}"))
            results.append(quantity * price)
    for name, rows in sheets.items():
        page = book.create_sheet(name)
        for row in rows:
            page.append(row)
    made = io.BytesIO()
    book.save(made)
    return with_results(made.getvalue(), results) if saved else made.getvalue()


def with_results(content: bytes, results: list) -> bytes:
    left = iter(results)

    def fill(name: str, data: bytes) -> bytes:
        if not name.startswith("xl/worksheets/"):
            return data
        text = data.decode()
        return re.sub(r"(</f>)<v\s*/>|(</f>)<v></v>", lambda _: f"</f><v>{next(left)}</v>", text)

    return change(content, fill)


def change(content: bytes, edit) -> bytes:
    """The workbook with each part as `edit` gives it back."""
    made = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(content)) as old, zipfile.ZipFile(made, "w", 8) as new:
        for name in old.namelist():
            data = edit(name, old.read(name))
            if data is not None:
                new.writestr(name, data)
    return made.getvalue()


def orders(delimiter: str = ",", encoding: str = "utf-8") -> bytes:
    text = io.StringIO()
    writer = csv.writer(text, delimiter=delimiter, lineterminator="\r\n")
    writer.writerows([ORDER_HEADER, *ORDER_ROWS])
    return text.getvalue().encode(encoding)
