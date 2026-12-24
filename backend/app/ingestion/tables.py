"""Writes a table as text that can be cut without parting a value from its row and its column.

A block is a few whole rows below the title of their section:

    3.1 Services
    | Service: Poster printing | Time: 2 days |
    | Service: Leaflet printing | Time: 3 days |

A row names its columns itself when the column headers are certain. They are certain when the file
marks them, or when they look different from the rows below. Otherwise nothing is claimed: the
cells stand side by side, and the first row is repeated at the top of each block:

    | Service desk | Extension 4001 |

Nothing here reads the words. `chunking` recognises blocks by their lines and never cuts a row.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace

# Leaves room for a title within a passage (chunking.MAX_CHARS).
BLOCK_CHARS = 640
TITLE_CHARS = 100
# The cells that name a row, repeated on each line when the row is too long for one block.
NAME_CELLS = 2
NAME_CHARS = 200
HEADER_ROWS = 3
SPACES = re.compile(r"\s+")
SENTENCE = re.compile(r"(?<=[.!?؟;؛])\s+")


@dataclass(frozen=True)
class Look:
    """What tells column headers from rows. None: unknown."""

    bold: bool = False
    colour: object = None
    fill: object = None

    def differs(self, others: Sequence["Look"]) -> bool:
        """From the next row, and from nearly all rows. A fill alone can be a striped table, so
        then no other row may have it."""
        if not others or self == others[0]:
            return False
        same = sum(look == self for look in others)
        if (self.bold, self.colour) == (others[0].bold, others[0].colour):
            return same == 0 and len(others) > 1
        return same * 3 <= len(others)


@dataclass(frozen=True)
class Row:
    """One text for each column. A merged cell has its text in every column and row it covers,
    under one number in `cells`."""

    texts: tuple[str, ...]
    cells: tuple[object, ...]
    look: Look = Look()
    header: bool = False

    def whole(self) -> bool:
        """One cell across the table."""
        return len(self.texts) > 1 and len(set(self.cells)) == 1

    def distinct(self) -> list[str]:
        found = {cell: text for cell, text in zip(self.cells, self.texts, strict=True) if text}
        return list(found.values())


@dataclass(frozen=True)
class Head:
    """What the rows of a table repeat, also on the pages it continues on."""

    title: str = ""
    # Empty: not certain, so `first` is repeated instead.
    labels: tuple[str, ...] = ()
    first: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = field(default=())


def clean(text: str) -> str:
    return SPACES.sub(" ", text.replace("|", "/")).strip()


# A number that is not a year.
AMOUNT = re.compile(r"(?!\d{4}$)[^\w\s]*\s?\d[\d.,٫٬\s]*[^\w\s]*")


def split_head(rows: Sequence[Row], title: str = "") -> tuple[Head, list[Row]]:
    """The column headers, and the rows below them."""
    rows = [row for row in rows if any(row.texts)]
    while len(rows) > 1 and rows[0].whole() and len(rows[0].texts[0]) <= TITLE_CHARS:
        title = f"{title} — {rows[0].texts[0]}" if title else rows[0].texts[0]
        rows = rows[1:]
    if not rows:
        return Head(title), []
    count = 0
    while count < len(rows) and rows[count].header:
        count += 1
    if not count:
        count = 1
        while count < min(HEADER_ROWS, len(rows)) and rows[count].look == rows[0].look:
            count += 1
        certain = rows[0].look.differs([row.look for row in rows[count:]])
        # An amount names no column, and "Name:" above "Address:" is a form.
        names = [row.texts[0] for row in rows[:1] + rows[count:]]
        if any(AMOUNT.fullmatch(text) for text in rows[0].texts) or (
            sum(name.endswith((":", "：")) for name in names) * 2 > len(names)
        ):
            certain = False
        if not certain or len(rows[0].distinct()) < 2:
            return Head(title, first=rows[0].texts), rows
    if count == len(rows):
        return Head(title, first=rows[0].texts), rows
    labels = []
    for column in range(len(rows[0].texts)):
        parts: dict[object, str] = {}
        for row in rows[:count]:
            if row.texts[column]:
                parts.setdefault(row.cells[column], row.texts[column].rstrip(" :"))
        labels.append(" / ".join(dict.fromkeys(parts.values())))
    return Head(title, tuple(labels), rows=tuple(row.texts for row in rows[:count])), rows[count:]


def without_repeated_head(rows: Sequence[Row], head: Head) -> list[Row]:
    """On a page where the table continues, its column headers may be printed again."""
    repeated = head.rows or (head.first,)
    if [row.texts for row in rows[: len(repeated)]] == list(repeated):
        return list(rows[len(repeated) :])
    return list(rows)


def write(head: Head, rows: Sequence[Row]) -> list[str]:
    """The blocks of these rows."""
    blocks: list[str] = []
    lines: list[str] = []
    group = ""

    def top() -> list[str]:
        title = f"{head.title} — {group}" if head.title and group else head.title or group
        found = [_cut(title, TITLE_CHARS)] if title else []
        # A row with figures in it names no columns.
        if not head.labels and head.first and not any(c.isdigit() for c in "".join(head.first)):
            found.append(_line(head.first)[: BLOCK_CHARS // 2])
        return found

    def finish() -> None:
        if lines:
            above = top()
            # The first row is already there when it is its own turn.
            body = lines[1:] if above and len(lines) > 1 and lines[0] == above[-1] else lines
            above = above[:-1] if above and body == above[-1:] else above
            blocks.append("\n".join([*above, *body]))
            lines.clear()

    for number, row in enumerate(rows):
        if not any(row.texts):
            continue
        if row.whole() and len(row.texts[0]) <= TITLE_CHARS and number + 1 < len(rows):
            finish()
            group = row.texts[0]
            continue
        room = BLOCK_CHARS - sum(len(line) + 1 for line in top())
        for line in _lines(row, head.labels, room):
            if lines and sum(len(x) + 1 for x in lines) + len(line) > room:
                finish()
            lines.append(line)
    finish()
    return blocks


def _line(cells: Sequence[str]) -> str:
    return f"| {' | '.join(cells)} |"


def _cells(row: Row, labels: tuple[str, ...]) -> list[str]:
    if not labels:
        return list(row.texts)
    found, done = [], set()
    for cell, text in zip(row.cells, row.texts, strict=True):
        if cell in done:
            continue
        done.add(cell)
        if text:
            covered = [
                label for c, label in zip(row.cells, labels, strict=True) if c == cell and label
            ]
            label = " / ".join(dict.fromkeys(covered))
            found.append(f"{label}: {text}" if label else text)
    return found


def _lines(row: Row, labels: tuple[str, ...], room: int) -> list[str]:
    """The row on one line, or on several that each begin with the cells that name it."""
    cells = _cells(row, labels)
    if len(_line(cells)) <= room:
        return [_line(cells)]
    names: list[str] = []
    for cell in cells[:NAME_CELLS]:
        if len(_line([*names, cell])) > min(NAME_CHARS, room // 2):
            break
        names.append(cell)
    lines, current = [], list(names)
    for column, cell in enumerate(cells[len(names) :], start=len(names)):
        start = ""
        if labels:
            label, found, text = cell.partition(": ")
            start, cell = (f"{label}: ", text) if found and label in labels else ("", cell)
        # Without headers the place in the row is all that names a value.
        empty = [] if labels else [""] * (column - len(names))
        width = max(room - len(_line([*names, *empty, start])), 80)
        for piece in _pieces(cell, width):
            full = [*current, f"{start}{piece}"]
            if labels and len(_line(full)) <= room:
                current = full
                continue
            if labels:
                if len(current) > len(names):
                    lines.append(_line(current))
                current = [*names, f"{start}{piece}"]
            else:
                lines.append(_line([*names, *empty, piece]))
    if labels and len(current) > len(names):
        lines.append(_line(current))
    return lines


def _pieces(text: str, width: int) -> list[str]:
    """At sentence ends, else at spaces, else anywhere."""
    pieces: list[str] = []
    for sentence in SENTENCE.split(text):
        for word in [sentence] if len(sentence) <= width else sentence.split(" "):
            for part in (word[n : n + width] for n in range(0, len(word), width)):
                if pieces and len(pieces[-1]) + 1 + len(part) <= width:
                    pieces[-1] += f" {part}"
                else:
                    pieces.append(part)
    return pieces


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


def with_text(row: Row, texts: Sequence[str]) -> Row:
    return replace(row, texts=tuple(texts))
