"""The last check of the judge before release: 36 sentences, half of them false.

- 16 about rows of tables in the other language, which no other set has;
- 4 about rows of tables in the same language;
- 8 facts across languages and 8 that name their document, taken from the older sets by position.

The table rows are read from the invented Word agreements with the app's own reader and cut as in
the app. The sentences are made by rule and were fixed before the first run. Held-out parts are
never read.
"""

import tempfile
from pathlib import Path

from app.ingestion.chunking import passages
from app.ingestion.inspect_file import MAX_PAGES
from app.ingestion.parse_file import extract
from tests import cross_set, table_crowd, table_set, title_set

# Of a sentence with a wrong value: what is taken from the next row.
MISTAKES = ("time", "fee", "both")
Row = tuple[str, str, bool, str, str, str, str]  # id, pair, true, kind, sentence, title, passage


def _sentence(name: str, days: int, fee: int, arabic: bool) -> str:
    if arabic:
        return f"تستغرق خدمة {name} {table_set._ar_days(days)} ورسومها {fee} ريالا."
    return f"{name} takes {table_set._days(days)} and costs QAR {fee}."


def _values(agreement: int, row: int) -> tuple[int, int]:
    """As table_crowd counts them. Checked against the written row in `_tables`."""
    n = agreement * table_crowd.ROWS + row
    return 2 + n * 7 % 29, 20 + n * 13 % 461


def _cut(agreement: table_crowd.Agreement) -> list[str]:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "agreement.docx"
        path.write_bytes(agreement.docx())
        _, items = extract(path, "docx", 1, MAX_PAGES)
    return [p.text for item in items for p in passages(item["text"])]


def _tables() -> list[Row]:
    out = []
    # Four agreements of each language are asked about across languages, two within.
    for n, across in [*((n, True) for n in (0, 1, 2, 3, 10, 11, 12, 13)), (4, False), (14, False)]:
        agreement = table_crowd.AGREEMENTS[n]
        held, cut = "ar" if agreement.arabic else "en", _cut(agreement)
        spoken = agreement.arabic is not across
        for row, true in ((3, True), (9, False)):
            written = agreement.own.rows[row]
            name = agreement.other_names[row] if across else written[0]
            (days, fee), (other_days, other_fee) = _values(n, row), _values(n, row + 1)
            assert str(fee) in written[2] and (str(days) in written[1] or days < 3)
            mistake = "true" if true else MISTAKES[n % 3]
            if mistake in ("time", "both"):
                days = other_days
            if mistake in ("fee", "both"):
                fee = other_fee
            [passage] = [p for p in cut if all(value in p for value in written)]
            out.append(
                (
                    f"row-{n}-{row}-{mistake}",
                    f"{'ar' if spoken else 'en'} on {held}",
                    true,
                    f"table row, {'other' if across else 'same'} language",
                    _sentence(name, days, fee, spoken),
                    agreement.title,
                    passage,
                )
            )
    return out


def _facts() -> list[Row]:
    out = []
    for doc, source in cross_set.TUNING.items():
        mine = [s for s in cross_set.sentences(cross_set.TUNING) if s.doc == doc]
        for true in (True, False):
            for s in [s for s in mine if (s.mistake is None) is true][:2]:
                passage = next(p.text for p in passages(cross_set.text(doc)) if s.anchor in p.text)
                pair = f"{'ar' if source == 'en' else 'en'} on {source}"
                out.append((f"fact-{s.id}", pair, true, "fact", s.text, "", passage))
    return out


def _named() -> list[Row]:
    out = []
    for direction, wanted in (
        ("ar->en", (("according", None), ("translated", "value"))),
        ("en->ar", (("according", None), ("translated", "value"))),
        ("en", (("at", None), ("at", "name"))),
        ("ar", (("at", None), ("at", "name"))),
    ):
        spoken, _, held = direction.partition("->")
        for form, mistake in wanted:
            c = next(
                c
                for c in title_set.CLAIMS
                if (c.direction, c.form, c.mistake) == (direction, form, mistake)
            )
            pair = f"{spoken} on {held or spoken}"
            kind = "names its document"
            out.append((f"named-{c.id}", pair, mistake is None, kind, c.text, c.title, c.passage))
    return out


def rows() -> list[Row]:
    return [*_tables(), *_facts(), *_named()]
