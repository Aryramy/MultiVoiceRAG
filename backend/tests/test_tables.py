"""Every value of a table stays in one passage with its row and its column header, in PDF and Word
files, in English and Arabic. All files are invented (tests/table_set.py)."""

import json
import re

import pytest

from app.ingestion import parse_file, tables
from app.ingestion.chunking import MAX_CHARS, passages
from app.ingestion.inspect_file import MAX_PAGES
from app.ingestion.parse_file import extract
from app.ingestion.pdf_layout import with_hyphens
from tests import samples, table_set
from tests.table_set import TABLES, Table

PRINTED = table_set.FOLDER / "printed"
TRUTH = json.loads((PRINTED / "truth.json").read_text(encoding="utf-8"))


def squeezed(text: str) -> str:
    return re.sub(r"\s+", "", text)


def cut(items) -> list[str]:
    return [p.text for item in items for p in passages(item["text"])]


@pytest.fixture(scope="module", params=["pdf", "docx"])
def agreement(request) -> tuple[str, list[dict], list[str]]:
    path = table_set.PDF if request.param == "pdf" else table_set.DOCX
    _, items = extract(path, request.param, 1, MAX_PAGES)
    return request.param, items, cut(items)


def names(table: Table) -> list[str]:
    if not table.above:
        return list(table.headers)
    above = [text for text, wide in table.above for _ in range(wide)]
    return [
        header if header == group else f"{group} / {header}"
        for group, header in zip(above, table.headers, strict=True)
    ]


def written(table: Table, row: tuple[str, ...]) -> str:
    cells = row if table.plain else map(": ".join, zip(names(table), row, strict=True))
    return squeezed("| " + " | ".join(cells) + " |")


@pytest.mark.parametrize("table", TABLES, ids=lambda t: f"{'ar' if t.rtl else 'en'}-{t.section}")
def test_every_row_keeps_its_headers_and_values(agreement, table):
    _, _, cuts = agreement
    lines = [[squeezed(line) for line in passage.split("\n")] for passage in cuts]
    for row in table.rows:
        found = [passage for passage in lines if written(table, row) in passage]
        assert found, row
        # The passage says which table it is from.
        above = found[0][: found[0].index(written(table, row))]
        assert any(squeezed(table.section) in line for line in above), row


def test_there_are_no_other_rows(agreement):
    """So no value stands beside a wrong name, and no footer has become a row."""
    _, _, cuts = agreement
    true = {written(table, row) for table in TABLES for row in table.rows}
    rows = {squeezed(line) for p in cuts for line in p.split("\n") if line.startswith("|")}
    assert rows == true


def test_no_passage_cuts_a_row_or_is_too_long(agreement):
    _, _, cuts = agreement
    for passage in cuts:
        assert len(passage) <= MAX_CHARS
        for line in passage.split("\n"):
            assert line.startswith("|") == line.endswith("|"), line


def test_contents_headers_and_footers_are_not_passages():
    _, items = extract(table_set.PDF, "pdf", 1, MAX_PAGES)
    cuts = cut(items)
    assert not [p for p in cuts if "....." in p]
    # Kept once, on the first page: a header can be the only place with the document's name.
    assert sum(table_set.HEADER in p for p in cuts) == 1
    assert sum(table_set.FOOTER[0] in p for p in cuts) == 1
    assert all(table_set.HEADER in item["left_out"] for item in items[1:])


def test_pages_read_in_parts_are_the_same_as_all_at_once():
    """The worker reads a few pages at a time, and a table can go on across the parts."""
    _, whole = extract(table_set.PDF, "pdf", 1, MAX_PAGES)
    parts = [
        item
        for first in range(1, len(whole) + 1, 2)
        for item in extract(table_set.PDF, "pdf", first, first + 1)[1]
    ]
    assert parts == whole


def test_joined_arabic_letters_are_in_order():
    """PDFium gives lam and alef the wrong way round where a file draws them as one shape."""
    _, items = extract(table_set.PDF, "pdf", 1, MAX_PAGES)
    text = "\n".join(item["text"] for item in items)
    assert "الإصلاح" in text and "ريالا" in text
    assert "اإلصالح" not in text and "رياال" not in text


@pytest.mark.parametrize("name", TRUTH)
def test_files_printed_by_a_browser(name):
    """They place every letter alone, so PDFium breaks Arabic words, and give wrapped cells one
    after the other. "bare" tables have no lines at all."""
    _, items = extract(PRINTED / f"{name}.pdf", "pdf", 1, MAX_PAGES)
    assert not [item for item in items if "layout_error" in item]
    truth = TRUTH[name]
    true = [
        squeezed("|" + "|".join(f"{h}:{v}" for h, v in zip(truth["headers"], r, strict=True)) + "|")
        for r in truth["rows"]
    ]
    rows = [squeezed(line) for p in cut(items) for line in p.split("\n") if line.startswith("|")]
    assert rows == true


# What must not become a table


def pdf_text(tmp_path, lines, rules=()) -> str:
    content = samples.text_pdf([lines], rules=list(rules))
    _, items = extract(samples.write(tmp_path, content), "pdf", 1, 1)
    assert "layout_error" not in items[0]
    return items[0]["text"]


def test_text_in_two_columns_stays_text(tmp_path):
    left = [f"the left column goes on in line {n} here" for n in range(12)]
    right = [f"the right column has its own line {n} too" for n in range(12)]
    lines = [(60, 700 - 14 * n, t) for n, t in enumerate(left)]
    lines += [(330, 700 - 14 * n, t) for n, t in enumerate(right)]
    text = pdf_text(tmp_path, lines)
    assert "|" not in text
    assert text.index(left[-1]) < text.index(right[0])


def test_lists_and_short_lines_stay_as_they_are(tmp_path):
    lines = [(60, 700, "What to bring:")]
    for n, word in enumerate(["a valid card", "the signed form", "the old key", "a pen"]):
        lines += [(60, 680 - 16 * n, "•"), (80, 680 - 16 * n, word)]
    text = pdf_text(tmp_path, lines)
    assert "|" not in text
    assert "the signed form" in text


def frame(xs, ys) -> list[tuple[float, float, float, float]]:
    """Every line of a grid."""
    across = [(xs[0], y, xs[-1], y) for y in ys]
    return across + [(x, ys[0], x, ys[-1]) for x in xs]


def test_justified_text_is_not_a_table(tmp_path):
    """Wide spaces, but the words do not stand below one another."""
    words = "this agreement states that both sides have the power to enter into it today".split()
    lines, x, y = [], 60.0, 700
    for n in range(28):
        word = words[n * 5 % len(words)]
        if x + 6 * len(word) > 520:
            x, y = 60.0, y - 16
        lines.append((x, y, word))
        x += 6 * len(word) + 14
    assert "|" not in pdf_text(tmp_path, lines)


def test_a_line_through_words_does_not_cut_them(tmp_path):
    words = ["the committee meets again", "in the seminar room above", "to discuss the harvest"]
    lines = [(60, 700 - 20 * n, t) for n, t in enumerate(words)]
    text = pdf_text(tmp_path, lines, frame([50, 95, 260], [650, 672, 692, 715]))
    assert "|" not in text
    assert all(line in text for line in words)


def test_rows_without_a_line_between_them_are_kept_apart(tmp_path):
    """One box around the figures of two years."""
    lines = [(60, 700, "Year"), (160, 700, "Guests"), (260, 700, "Share")]
    for n, row in enumerate([("2029", "7,723", "102.6"), ("2030", "7,793", "100.9")]):
        lines += [(x, 676 - 14 * n, t) for x, t in zip((60, 160, 260), row, strict=True)]
    text = pdf_text(tmp_path, lines, frame([50, 150, 250, 350], [650, 692, 715]))
    assert "| 2029 | 7,723 | 102.6 |" in text
    assert "| 2030 | 7,793 | 100.9 |" in text


def test_an_amount_or_a_form_field_is_not_a_column_header():
    header, body = tables.Look(bold=True), tables.Look()

    def head(*rows):
        found = [
            tables.Row(row, tuple((n, c) for c in range(len(row))), body if n else header)
            for n, row in enumerate(rows)
        ]
        return tables.split_head(found)[0].labels

    assert head(("Item", "2029"), ("Novel", "12"), ("Map", "9")) == ("Item", "2029")
    assert head(("Total", "79,053"), ("Novel", "12"), ("Map", "9")) == ()
    assert head(("Name:", "Reem"), ("City:", "Doha"), ("Desk:", "4")) == ()


def test_characters_outside_the_first_plane_can_be_saved():
    """PDFium gives them as two halves, which no database takes."""
    assert with_hyphens("a\ud83d\ude00b \ud83d c") == "a\U0001f600b  c"


def test_only_page_numbers_may_count_in_a_header(tmp_path):
    pages = [
        [
            (60, 810, "Harbour Shipping"),
            (60, 790, f"Invoice {1001 + n}"),
            *((60, 700 - 20 * k, f"{text} {n * 7 + k}") for k, text in enumerate("abcd")),
            (60, 30, f"Page {n + 1} of 5"),
        ]
        for n in range(5)
    ]
    _, items = extract(samples.write(tmp_path, samples.text_pdf(pages)), "pdf", 1, 5)
    assert [f"Invoice {1001 + n}" in item["text"] for n, item in enumerate(items)] == [True] * 5
    assert items[3]["left_out"] == "Harbour Shipping\nPage 4 of 5"


def test_a_price_list_is_not_a_table_of_contents(tmp_path):
    items = ["Coffee", "Tea", "Lemonade", "Soup of the day"]
    lines = [(60, 700 - 16 * n, f"{t} .......... {7 + n}") for n, t in enumerate(items)]
    text = pdf_text(tmp_path, lines)
    # A contents page goes up in page numbers of this document, which has one page.
    assert all(item in text for item in items)


def test_a_page_that_cannot_be_laid_out_keeps_its_plain_text(tmp_path, monkeypatch):
    def fail(self, number):
        raise IndexError

    monkeypatch.setattr(parse_file.Reader, "read", fail)
    content = samples.text_pdf([[(72, 700, "still here")]])
    _, items = extract(samples.write(tmp_path, content), "pdf", 1, 1)
    assert items == [
        {"number": 1, "text": "still here", "images": False, "layout_error": "IndexError"}
    ]
