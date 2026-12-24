"""Reads PDF pages by the position of what is on them. Runs only inside the sandbox.

What a plain text extraction loses, and this keeps:
- Tables with ruling lines, or with columns kept apart by space, become rows (`tables`). A table
  that continues on the next page keeps its title and column headers there, and a row that the
  page end cuts in two is put together on the page where it starts.
- Headers and footers that repeat are kept only on the first page that has them. Lines of a
  contents page (a title, leader dots, a page number) are left out.
- Arabic letters drawn as one joined shape (لا) come out in the right order, and so do numbers and
  Latin words within an Arabic line.

Everything is decided by position and shape, never by words. A page where nothing of this is found
gives exactly the text PDFium extracts. Where the shape is not clear, the text stays as it was.
"""

import ctypes
import re
import statistics
import sys
import unicodedata
from bisect import bisect
from collections import OrderedDict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field

import pypdfium2
import pypdfium2.raw as pdfium

from app.ingestion import tables
from app.ingestion.chunking import is_heading
from app.ingestion.tables import Head, Look, Row

Box = tuple[float, float, float, float]  # left, bottom, right, top
Part = tuple[str, Box, int, int]  # with its first and last character

# A drawing with more lines than this is a picture, not a table.
MAX_SEGMENTS = 20_000
MAX_RULES = 1_500
MAX_CELLS = 5_000
MAX_SHADES = 200_000
# Pages looked back for the column headers of a table that goes on and on.
MAX_BACK = 150
KEPT_PAGES = 6

THIN = 3.0
TOUCH = 3.0
SAME_EDGE = 4.0
# Space between columns without ruling lines, in heights of a line and at least in points.
COLUMN_GAP = (0.8, 8.0)
MIN_ROWS = 3
NUMBERS = re.compile(r"[^\w\s]*\d[\d.,٫٬/:-]*[^\w\s]*")
MAX_ROW_LINES = 40
# Headers and footers are looked for in this share of the page, at the top and at the bottom.
MARGIN = 0.13
NEIGHBOURS = (-1, 1, -2, 2)

LEADER = re.compile(r"(?:[.·․‥…]\s?){4,}")
NUMBER = re.compile(r"\d+")
# Without the s of "the reader's".
WORDS = re.compile(r"(?<!['’])\b[^\W\d_]+")
MARKER = re.compile(r"[^\w\s]*|[(]?\w{1,3}[.)]+")
MIN_CONTENTS = 3
# Without the digits, which run from left to right in Arabic as well.
ARABIC = re.compile(r"[\u0600-\u065f\u066a-\u06ef\u06fa-\u06ff\u0750-\u077f\u08a0-\u08ff]")
# The parts of a line that are turned round, or not, as one.
PART = re.compile(
    ARABIC.pattern + "+"
    r"|[#$%°+-]?\d+(?:[.,:/٫٬-]\d+)*[%°]?"
    r"|[^\W\d_]+|\S"
)
BRACKETS = str.maketrans("()[]{}<>«»", ")(][}{><»«")
BOLD = re.compile(r"bold|black|heavy", re.IGNORECASE)
# PDFium's mark for a hyphen at the end of a line.
HYPHENS = "\x02\ufffe"
HYPHEN = re.compile(r"[\x02\ufffe]\n?")


def with_hyphens(text: str) -> str:
    """With plain line breaks, and words that go on after a hyphen in one piece."""
    # PDFium gives a character outside the first 65,536 as two halves.
    text = text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "ignore")
    return HYPHEN.sub("-", text.replace("\r\n", "\n").replace("\r", "\n"))


def _ligatures() -> frozenset[str]:
    """Letters that Unicode knows as one joined Arabic shape, such as لا, in reading order."""
    found = set()
    for code in (*range(0xFB50, 0xFE00), *range(0xFE70, 0xFEFD)):
        letters = unicodedata.normalize("NFKC", chr(code))
        if len(letters) > 1 and all(unicodedata.category(c) == "Lo" for c in letters):
            found.add(letters)
    return frozenset(found)


LIGATURES = _ligatures()


@dataclass
class Line:
    """Characters `start` to `end` of the page that follow one another."""

    start: int
    end: int
    text: str
    box: Box
    bold: bool = False
    # Pieces with wide space between them, each with how its first character looks.
    pieces: list[tuple[list[int], Look]] = field(default_factory=list)


@dataclass
class Grid:
    box: Box
    # Of the columns, from left to right, in the first row and in the last one.
    edges: list[float]
    last_edges: list[float]
    rows: list[Row]
    start: int
    rtl: bool
    owned: set[int]
    # For each row and column: the bottom of the lowest text, or None.
    lows: list[list[float | None]]
    height: float
    # Columns with a cell over several rows.
    tall: set[int] = field(default_factory=set)
    title: Line | None = None
    # Goes on from the table right above it, with its columns moved a little.
    follows: bool = False

    @property
    def text(self) -> str:
        return "\n".join(" | ".join(row.texts) for row in self.rows)

    def goes_on_in(self, other: "Grid") -> bool:
        """Whether the first row of the other can follow the last one of this. Also on a page
        whose margins are wider on the other side."""
        if len(self.last_edges) != len(other.edges):
            return False
        moved = [a - b for a, b in zip(self.last_edges, other.edges, strict=True)]
        middle = statistics.median(moved)
        return all(abs(m - middle) <= SAME_EDGE + 1 for m in moved)


# Reading a page


class Page:
    """The characters, lines and ruled tables of one page. Turned pages are read as shown."""

    def __init__(
        self, document: pypdfium2.PdfDocument, number: int, words: Callable[[int], frozenset[str]]
    ) -> None:
        self.number, self.words = number, words
        page = document[number - 1]
        try:
            self.turn = page.get_rotation()
            self.outer = page.get_cropbox()
            text = page.get_textpage()
            try:
                self._read_text(text)
                self.images = next(page.get_objects([pdfium.FPDF_PAGEOBJ_IMAGE]), None) is not None
                rules, self.fills = self._read_paths(page)
                found = [] if rules is None else list(self._grids(text, *rules))
                self.grids = [g for g in found if len(g.rows) > 1]
                # One row alone is a table only if it goes on with one on the next page.
                self.single_rows = [g for g in found if len(g.rows) == 1]
                owned = {n for grid in self.grids for n in grid.owned}
                self.lines = self._lines(text, owned)
            finally:
                text.close()
        finally:
            page.close()
        left, bottom, right, top = self._turned(*self.outer)
        self.floor, self.ceiling = bottom, top
        self.width = right - left

    def _turned(self, left: float, bottom: float, right: float, top: float) -> Box:
        x0, y0, x1, y1 = self.outer
        if self.turn == 90:
            return bottom - y0, x1 - right, top - y0, x1 - left
        if self.turn == 180:
            return x1 - right, y1 - top, x1 - left, y1 - bottom
        if self.turn == 270:
            return y1 - top, left - x0, y1 - bottom, right - x0
        return left, bottom, right, top

    def _read_text(self, page: pypdfium2.PdfTextPage) -> None:
        raw, count = page.raw, page.count_chars()
        # As PDFium gives it, for the pages where nothing changes.
        self.plain = page.get_text_range()
        codes = [pdfium.FPDFText_GetUnicode(raw, n) for n in range(count)]
        self.chars = [chr(code) if 0 < code <= sys.maxunicode else "\ufffd" for code in codes]
        left, right, bottom, top = (ctypes.c_double() for _ in range(4))
        self.boxes: list[Box | None] = []
        for n in range(count):
            if self.chars[n].isspace() or not pdfium.FPDFText_GetCharBox(
                raw, n, left, right, bottom, top
            ):
                self.boxes.append(None)
                continue
            box = (left.value, bottom.value, right.value, top.value)
            self.boxes.append(self._turned(*box) if self.turn else box)
        joined = self._put_joined_letters_in_order(raw)
        self.respelt = self._put_words_in_order() or joined
        heights = [b[3] - b[1] for b in self.boxes if b and b[3] - b[1] > 1]
        self.height = statistics.median(heights) * 1.4 if heights else 10.0
        # Where PDFium has each character.
        self.index = list(range(count))
        self.respelt = self._put_strays_back() or self.respelt

    def _put_joined_letters_in_order(self, raw) -> bool:
        """PDFium turns Arabic lines round letter by letter, and so also the letters of one joined
        shape. Such letters share one place on the page."""
        x, y = ctypes.c_double(), ctypes.c_double()

        def origin(n: int) -> tuple[float, float]:
            pdfium.FPDFText_GetCharOrigin(raw, n, x, y)
            return x.value, y.value

        chars, changed, n = self.chars, False, 0
        while n < len(chars) - 1:
            end = n + 1
            if ARABIC.match(chars[n]) and self.boxes[n]:
                while (
                    end < len(chars)
                    and self.boxes[end] == self.boxes[n]
                    and ARABIC.match(chars[end])
                    and origin(end) == origin(n)
                ):
                    end += 1
                if end - n > 1 and "".join(reversed(chars[n:end])) in LIGATURES:
                    chars[n:end] = reversed(chars[n:end])
                    changed = True
            n = end
        return changed

    def _put_words_in_order(self) -> bool:
        """Arabic letters run from right to left on every page. Where PDFium gives a word the
        other way round, as with files that place each letter alone, it is turned back."""
        changed, n = False, 0
        while n < len(self.chars):
            groups: list[list[int]] = []
            while n < len(self.chars) and self.boxes[n] and ARABIC.match(self.chars[n]):
                if groups and self.boxes[n] == self.boxes[groups[-1][0]]:
                    groups[-1].append(n)
                else:
                    groups.append([n])
                n += 1
            n += 1
            middles = [(self.boxes[g[0]][0] + self.boxes[g[0]][2]) / 2 for g in groups]
            rising = sum(a < b for a, b in _pairs(middles))
            if rising * 2 > len(middles) - 1 > 0:
                order = [k for group in reversed(groups) for k in group]
                start, end = groups[0][0], groups[-1][-1] + 1
                self.chars[start:end] = [self.chars[k] for k in order]
                self.boxes[start:end] = [self.boxes[k] for k in order]
                changed = True
        return changed

    def _put_strays_back(self) -> bool:
        """The last letters of an Arabic line can come after the line below it."""
        spans = self._line_spans(set())
        around = [_around([b for b in self.boxes[start:end] if b]) for start, end in spans]
        follows: dict[int, list[int]] = {}
        for n, (start, end) in enumerate(spans):
            if not ARABIC.search("".join(self.chars[start:end])):
                continue
            for before in range(max(n - 3, 0), n - 1):
                a, b = around[before], around[n]
                gap = max(b[0] - a[2], a[0] - b[2])
                if _beside(a, b) and -1 < gap < 0.5 * self.height:
                    follows.setdefault(before, []).append(n)
                    break
        if not follows:
            return False
        moved = {n for found in follows.values() for n in found}
        order = list(range(spans[0][0]))
        for n in range(len(spans)):
            if n in moved:
                continue
            for k in (n, *follows.get(n, ())):
                end = spans[k + 1][0] if k + 1 < len(spans) else len(self.chars)
                order += range(spans[k][0], end)
        self.chars = [self.chars[k] for k in order]
        self.boxes = [self.boxes[k] for k in order]
        self.index = [self.index[k] for k in order]
        return True

    def text(self, start: int, end: int) -> str:
        return with_hyphens("".join(self.chars[start:end]))

    def printed(self, chars: Sequence[int], rtl: bool = False) -> str:
        """The characters of one printed line in reading order. PDFium's order is right except in
        Arabic, where numbers and Latin words change places: B12 turns into 12B."""
        text = self.chars[chars[0]]
        for before, n in zip(chars, chars[1:], strict=False):
            text += (" " if n - before > 1 else "") + self.chars[n]
        arabic = len(ARABIC.findall(text))
        others = sum(c.isalpha() for c in text) - arabic
        if not arabic:
            return text
        # From left to right, as on the page.
        parts = sorted(self._parts_of(chars), key=lambda part: part[1][0] + part[1][2])
        strong = [p[0] for p in parts if any(c.isalpha() for c in p[0])]
        if arabic < others and not (rtl and ARABIC.match(strong[-1])):
            return text
        # Latin words, and what stands between them or right after them, read left to right.
        turned: list[Part] = []
        n = len(parts) - 1
        while n >= 0:
            first = n
            while first > 0 and not ARABIC.search(parts[first - 1][0]):
                first -= 1
            latin = [k for k in range(first, n + 1) if _latin(parts[k][0])]
            if ARABIC.search(parts[n][0]) or not latin:
                turned.append(parts[n])
                n -= 1
                continue
            start, end = latin[0], latin[-1]
            numbers = [k for k in range(end + 1, n + 1) if parts[k][0][-1].isdigit()]
            between = [parts[k][0] for k in range(end + 1, (numbers or [end])[0])]
            if numbers and not between:
                end = numbers[0]
            before = [k for k in range(first, start) if parts[k][0][0].isdigit()]
            if before and before[-1] == start - 1:
                start = before[-1]
            turned += parts[n:end:-1]
            turned += parts[start : end + 1]
            n = start - 1
        line, last = turned[0][0], turned[0]
        for part in turned[1:]:
            line += (" " if self._apart(last, part) else "") + part[0]
            last = part
        return _brackets(line)

    def _apart(self, one: "Part", other: "Part") -> bool:
        """Two parts have a space between them if the file has one there, or if there is room."""
        gap = max(other[1][0] - one[1][2], one[1][0] - other[1][2])
        if gap < 0.1 * self.height:
            return False
        first, second = sorted((one, other), key=lambda part: part[2])
        between = self.chars[first[3] + 1 : second[2]]
        if between and all(c.isspace() and c not in "\r\n" for c in between):
            return True
        if between:
            return gap > 0.25 * self.height
        return gap > 0.3 * self.height and (one[0] in "()[]{}«»" or other[0] in "()[]{}«»")

    def _parts_of(self, chars: Sequence[int]) -> Iterator["Part"]:
        run: list[int] = []
        for n, following in zip(chars, [*chars[1:], None], strict=True):
            run.append(n)
            if following is not None and following - n == 1:
                continue
            text = "".join(self.chars[k] for k in run)
            for part in PART.finditer(text):
                own = run[part.start() : part.end()]
                yield part[0], _around([self.boxes[k] for k in own]), own[0], own[-1]
            run = []

    def _lines(self, raw, owned: set[int]) -> list[Line]:
        self.reordered: set[int] = set()
        lines = []
        for start, end in self._line_spans(owned):
            here = [k for k in range(start, end) if self.boxes[k]]
            bold = self._bold(raw, start) and self._bold(raw, start + (end - start) // 2)
            text = self.text(start, end).strip()
            if ARABIC.search(text):
                ordered = self.printed(here)
                if ordered.split() != text.split():
                    text = ordered
                    self.reordered.add(start)
            box = _around([self.boxes[k] for k in here])
            lines.append(Line(start, end, text, box, bold, self._pieces(raw, here)))
        return lines

    def _line_spans(self, owned: set[int]) -> list[tuple[int, int]]:
        """Lines as PDFium breaks them. In Arabic, where it also breaks within words and runs on
        from one line into the next, by the height at which the letters stand."""
        found: list[tuple[int, int, Box, bool]] = []
        last = None
        for n, box in enumerate(self.boxes):
            if n in owned:
                last = None
            if box is None or n in owned:
                continue
            arabic = ARABIC.match(self.chars[n]) is not None
            if last is None:
                found.append((n, n + 1, box, arabic))
            else:
                start, _, line, had = found[-1]
                broken = any(c in "\r\n" for c in self.chars[last + 1 : n])
                if _beside(line, box) if arabic or had else not broken:
                    found[-1] = (start, n + 1, _around([line, box]), arabic or had)
                else:
                    found.append((n, n + 1, box, arabic))
            last = n
        # A number or a Latin word at the front of an Arabic line may stand alone so far.
        joined: list[tuple[int, int, Box, bool]] = []
        for start, end, box, arabic in found:
            if joined and not any(k in owned for k in range(joined[-1][1], start)):
                first, _, line, had = joined[-1]
                if (arabic or had) and _beside(line, box):
                    joined[-1] = (first, end, _around([line, box]), True)
                    continue
            joined.append((start, end, box, arabic))
        return [(start, end) for start, end, _, _ in joined]

    def _pieces(self, raw, chars: list[int]) -> list[tuple[list[int], Look]]:
        room = max(COLUMN_GAP[0] * self.height, COLUMN_GAP[1])
        pieces: list[list[int]] = []
        right = 0.0
        for n in sorted(chars, key=lambda k: self.boxes[k][0]):
            box = self.boxes[n]
            if not pieces or box[0] - right > room:
                pieces.append([])
                right = box[2]
            pieces[-1].append(n)
            right = max(right, box[2])
        return [
            (sorted(p), self._look(raw, [(_around([self.boxes[n] for n in p]), sorted(p))]))
            for p in pieces
        ]

    def _bold(self, raw, index: int) -> bool:
        while index > 0 and self.boxes[index] is None:
            index -= 1
        if pdfium.FPDFText_GetFontWeight(raw.raw, self.index[index]) >= 600:
            return True
        name, flags = ctypes.create_string_buffer(128), ctypes.c_int()
        size = pdfium.FPDFText_GetFontInfo(raw.raw, self.index[index], name, 128, flags)
        return size > 0 and bool(BOLD.search(name.value.decode("utf-8", "replace")))

    def _look(self, raw, cells: list[tuple[Box, list[int]]]) -> Look:
        """Of the cells that begin in one row."""
        bold, colours, fills = [], set(), set()
        parts = [ctypes.c_uint() for _ in range(4)]
        for box, chars in cells:
            fills.add(self._fill(box))
            if chars:
                bold.append(self._bold(raw, chars[0]))
                pdfium.FPDFText_GetFillColor(raw.raw, self.index[chars[0]], *parts)
                colours.add(tuple(p.value for p in parts[:3]))
        return Look(bool(bold) and all(bold), frozenset(colours), frozenset(fills))

    def _fill(self, box: Box) -> tuple[int, ...] | None:
        x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        return _shade(self.fills, x, y)

    # Ruling lines

    def _read_paths(self, page: pypdfium2.PdfPage):
        """Horizontal lines as (y, from, to), vertical ones as (x, from, to), and filled areas."""
        across: list[tuple[float, float, float]] = []
        down: list[tuple[float, float, float]] = []
        fills: list[tuple[Box, tuple[int, ...]]] = []
        budget = MAX_SEGMENTS

        def add(box: Box) -> None:
            left, bottom, right, top = self._turned(*box) if self.turn else box
            if top - bottom <= THIN and right - left > THIN:
                across.append(((top + bottom) / 2, left, right))
            elif right - left <= THIN and top - bottom > THIN:
                down.append(((left + right) / 2, bottom, top))

        for path, matrix in _paths(page):
            count = pdfium.FPDFPath_CountSegments(path)
            budget -= max(count, 1)
            if budget < 0:
                return None, []
            fill, stroke = ctypes.c_int(), ctypes.c_int()
            pdfium.FPDFPath_GetDrawMode(path, fill, stroke)
            if not (fill.value or stroke.value):
                continue
            for points, straight in _subpaths(path, count, matrix):
                xs, ys = [p[0] for p in points], [p[1] for p in points]
                box = (min(xs), min(ys), max(xs), max(ys))
                if min(box[2] - box[0], box[3] - box[1]) <= THIN:
                    add(box)
                    continue
                if fill.value and straight:
                    parts = [ctypes.c_uint() for _ in range(4)]
                    pdfium.FPDFPageObj_GetFillColor(path, *parts)
                    if parts[3].value:
                        area = self._turned(*box) if self.turn else box
                        fills.append((area, tuple(p.value for p in parts[:3])))
                if stroke.value:
                    for (x0, y0), (x1, y1) in zip(points, points[1:], strict=False):
                        add((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))
        return (_merged(across), _merged(down)), fills

    def _grids(self, raw, across, down) -> Iterator[Grid]:
        if not across or len(across) + len(down) > MAX_RULES:
            return
        for h, v in _connected(across, down):
            above = None
            for part in _split(h, v):
                grid = self._ruled(raw, *part)
                if grid:
                    grid.follows = above is not None and len(above.edges) == len(grid.edges)
                    yield grid
                above = grid

    def _ruled(self, raw, across, down) -> Grid | None:
        left = min([x0 for _, x0, _ in across] + [x for x, _, _ in down])
        right = max([x1 for _, _, x1 in across] + [x for x, _, _ in down])
        bottom = min([y0 for _, y0, _ in down] + [y for y, _, _ in across])
        top = max([y1 for _, _, y1 in down] + [y for y, _, _ in across])
        xs = _edges([left, right, *(x for x, _, _ in down)])
        across = [*across, *self._colour_edges(across, (left, bottom, right, top), xs)]
        ys = _edges([bottom, top, *(y for y, _, _ in across)])
        if self._cut_words(xs, ys, down):
            return None
        across += self._number_edges(across, down, xs, ys)
        ys = _edges([bottom, top, *(y for y, _, _ in across)])
        columns, rows = len(xs) - 1, len(ys) - 1
        if columns < 2 or rows < 1 or columns * rows > MAX_CELLS:
            return None
        ys = ys[::-1]

        # Cells without a line between them are one cell.
        parent = list(range(rows * columns))

        def top_of(n: int) -> int:
            while parent[n] != n:
                parent[n] = parent[parent[n]]
                n = parent[n]
            return n

        for r in range(rows):
            for c in range(columns):
                x, y = (xs[c] + xs[c + 1]) / 2, (ys[r] + ys[r + 1]) / 2
                if c + 1 < columns and not _wall(down, xs[c + 1], y):
                    parent[top_of(r * columns + c + 1)] = top_of(r * columns + c)
                if r + 1 < rows and not _wall(across, ys[r + 1], x):
                    parent[top_of((r + 1) * columns + c)] = top_of(r * columns + c)
        members: dict[int, list[tuple[int, int]]] = {}
        for n in range(rows * columns):
            members.setdefault(top_of(n), []).append(divmod(n, columns))
        for cells in members.values():
            high, wide = {r for r, _ in cells}, {c for _, c in cells}
            if len(cells) != len(high) * len(wide):
                return None
        return self._grid(raw, xs, ys, members, down)

    def _cut_words(self, xs: list[float], ys: list[float], down) -> bool:
        """Lines that go through words belong to a drawing, or to a frame around text."""
        cut = 0
        for n, (a, b) in enumerate(_pairs(self.boxes)):
            if not a or not b or not (self.chars[n] + self.chars[n + 1]).isalpha():
                continue
            left, right = (a[0] + a[2]) / 2, (b[0] + b[2]) / 2
            y = (a[1] + a[3]) / 2
            if not ys[0] < y < ys[-1] or not _beside(a, b) or abs(right - left) > self.height:
                continue
            low, high = sorted((left, right))
            cut += any(low < x < high and _wall(down, x, y) for x in xs[1:-1])
        return cut * 3 > len(ys) - 1

    def _number_edges(self, across, down, xs, ys) -> list[tuple[float, float, float]]:
        """Several rows can stand between two lines. Then two columns or more hold one number
        below another, each beside a line of the first column."""
        found: list[tuple[float, float, float]] = []
        columns = len(xs) - 1
        if columns < 2:
            return []
        inside: dict[tuple[int, int], list[int]] = {}
        for n, box in enumerate(self.boxes):
            if box is None:
                continue
            x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
            r, c = bisect(ys, y) - 1, bisect(xs, x) - 1
            if 0 <= r < len(ys) - 1 and 0 <= c < columns:
                inside.setdefault((r, c), []).append(n)
        for r in range(len(ys) - 1):
            cells = [_stacked(self.boxes, inside.get((r, c), [])) for c in range(columns)]
            numbers = [
                rows
                for rows in cells
                if len(rows) > 1
                and all(NUMBERS.fullmatch("".join(self.chars[n] for n in row)) for row in rows)
            ]
            lines = [[_around([self.boxes[n] for n in row]) for row in rows] for rows in cells]
            names = max((lines[0], lines[-1]), key=lambda boxes: (len(boxes), boxes is lines[0]))
            if len(numbers) < 2 or not names:
                continue
            starts: list[Box] = []
            for row in (row for rows in numbers for row in rows):
                box = _around([self.boxes[n] for n in row])
                if not any(_beside(box, other) for other in starts):
                    starts.append(box)
            starts.sort(key=lambda box: -box[3])
            first = max(boxes[0][3] for boxes in lines if boxes)
            fits = all(any(_beside(box, name) for name in names) for box in starts)
            if not fits or first > starts[0][3] + 0.5 * self.height:
                continue
            for above, box in _pairs(starts):
                beside = [b for boxes in lines for b in boxes if _beside(b, box)]
                y = max(b[3] for b in beside) + 0.5
                if y >= above[1] + 1:
                    continue
                for c in range(columns):
                    x = (xs[c] + xs[c + 1]) / 2
                    # Not through a cell over several rows.
                    if _wall(across, ys[r], x) and _wall(across, ys[r + 1], x):
                        found.append((y, xs[c], xs[c + 1]))
        return found

    def _colour_edges(self, across, box: Box, xs: list[float]) -> list[tuple[float, float, float]]:
        """Between two rows there may be no line, only another background in every column."""
        left, bottom, right, top = box
        fills = [f for f in self.fills if f[0][1] < top and f[0][3] > bottom]
        middles = [(a + b) / 2 for a, b in zip(xs, xs[1:], strict=False)]
        found: list[tuple[float, float, float]] = []
        heights = sorted({round(y, 1) for (_, y0, _, y1), _ in fills for y in (y0, y1)})
        if len(heights) * len(fills) > MAX_SHADES:
            return []
        for y in heights:
            if not bottom + SAME_EDGE < y < top - SAME_EDGE:
                continue
            if any(abs(y - other[0]) <= SAME_EDGE for other in (*across, *found)):
                continue
            if all(_shade(fills, x, y + 2) != _shade(fills, x, y - 2) for x in middles):
                found.append((y, left, right))
        return found

    def _grid(
        self, raw, xs: list[float], ys: list[float], members: dict[int, list[tuple[int, int]]], down
    ) -> Grid | None:
        """`ys` from top to bottom. Each member is one cell and the places it covers."""
        rows, columns = len(ys) - 1, len(xs) - 1
        place = {spot: cell for cell, spots in members.items() for spot in spots}
        chars: dict[int, list[int]] = {cell: [] for cell in members}
        owned: set[int] = set()
        for n, box in enumerate(self.boxes):
            if box is None:
                continue
            x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
            if xs[0] <= x <= xs[-1] and ys[-1] <= y <= ys[0]:
                c = next(i for i in range(columns) if x <= xs[i + 1])
                r = next(i for i in range(rows) if y >= ys[i + 1])
                chars[place[r, c]].append(n)
                owned.add(n)
        filled = {cell for cell, found in chars.items() if found}
        with_text = {r for cell in filled for r, _ in members[cell]}
        across = {c for cell in filled for _, c in members[cell]}
        if len(across) < 2 or rows > 1 and (len(with_text) < 2 or len(filled) < 3):
            return None
        boxes = {
            cell: (
                xs[min(c for _, c in spots)],
                ys[max(r for r, _ in spots) + 1],
                xs[max(c for _, c in spots) + 1],
                ys[min(r for r, _ in spots)],
            )
            for cell, spots in members.items()
        }
        letters = [self.chars[n] for found in chars.values() for n in found]
        rtl = len(ARABIC.findall("".join(letters))) * 2 > sum(c.isalpha() for c in letters)
        texts = {cell: self._cell_text(found, boxes[cell], rtl) for cell, found in chars.items()}
        low = {
            cell: min(self.boxes[n][1] for n in found) if found else None
            for cell, found in chars.items()
        }
        spans = [({c for _, c in spots}, cell in filled) for cell, spots in members.items()]
        kept = _needed(columns, spans)
        spans = [({r for r, _ in spots}, cell in filled) for cell, spots in members.items()]
        kept_rows = _needed(rows, spans)
        if len(kept) < 2:
            return None
        order = kept[::-1] if rtl else kept
        found_rows, lows, seen = [], [], set()
        for r in kept_rows:
            cells = [place[r, c] for c in order]
            begin = [c for c in dict.fromkeys(cells) if c not in seen]
            seen.update(begin)
            look = self._look(raw, [(boxes[c], chars[c]) for c in begin])
            found_rows.append(Row(tuple(texts[c] for c in cells), tuple(cells), look))
            lows.append([low[c] for c in cells])
        tall = {
            n
            for n in range(len(order))
            if any(a.cells[n] == b.cells[n] for a, b in _pairs(found_rows))
        }

        def edges_of(r: int) -> list[float]:
            cells = list(dict.fromkeys(place[r, c] for c in kept))
            if len(cells) == len(kept):
                return [*(boxes[c][0] for c in cells), boxes[cells[-1]][2]]
            edges = [xs[0]]
            for one, two in _pairs(kept):
                edges.append(max(xs[one + 1 : two + 1], key=lambda x: _length(down, x)))
            return [*edges, xs[-1]]

        return Grid(
            (xs[0], ys[-1], xs[-1], ys[0]),
            edges_of(kept_rows[0]),
            edges_of(kept_rows[-1]),
            found_rows,
            min(owned),
            rtl,
            owned,
            lows,
            self.height,
            tall,
        )

    def _cell_text(self, found: list[int], box: Box, rtl: bool) -> str:
        """The lines of a cell, from top to bottom, on one line."""
        lines: list[list[int]] = []
        for n in found:
            here = self.boxes[n]
            if lines:
                last = self.boxes[lines[-1][-1]]
                middle = (here[1] + here[3]) / 2
                same = last[1] - 1 <= middle <= last[3] + 1 or (
                    here[1] - 1 <= (last[1] + last[3]) / 2 <= here[3] + 1
                )
                if same:
                    lines[-1].append(n)
                    continue
            lines.append([n])
        # Parts of one printed line, such as an accent drawn later, stay in the order given.
        tops = {k: max(self.boxes[n][3] for n in line) for k, line in enumerate(lines)}
        lines = [lines[k] for k in sorted(tops, key=lambda k: (-round(tops[k] / 3), k))]
        text = ""
        for k, line in enumerate(lines):
            part = self.printed(line, rtl)
            if k and text.endswith("-") and self.chars[lines[k - 1][-1]] in HYPHENS:
                text += part
            elif k and self._broken_word(lines[k - 1], line, box):
                text += part
            else:
                text += f" {part}" if text else part
            text = text.translate({ord(c): "-" for c in HYPHENS})
        return tables.clean(text)

    def _broken_word(self, line: list[int], following: list[int], box: Box) -> bool:
        """A word too long for its narrow cell goes on in the next line without a hyphen. It then
        fills a line of its own, and the whole word stands somewhere else in the document, or one
        more letter would not have fitted."""
        last, first = line[-1], following[0]
        if any(b - a > 1 for a, b in _pairs(line)):
            return False
        after = self.chars[last + 1] if last + 1 < len(self.chars) else ""
        if after == " " or not self.chars[last].isalpha() or not self.chars[first].islower():
            return False
        start = WORDS.findall("".join(self.chars[n] for n in line))[-1].lower()
        end = WORDS.match("".join(self.chars[first : following[-1] + 1]))[0].lower()
        known = self.words(self.number)
        if start + end in known:
            # "in" and "to" are words of their own.
            return start not in known or end not in known
        if len(end) == 1 and end not in known:
            return True
        margin = min(self.boxes[n][0] for n in line) - box[0]
        room = box[2] - margin - self.boxes[last][2]
        # The drawn letter is narrower than the space it takes.
        return room < 1.5 * (self.boxes[first][2] - self.boxes[first][0])


def _latin(part: str) -> bool:
    return part[0].isalpha() and not ARABIC.match(part[0])


def _brackets(line: str) -> str:
    """Brackets that stand back to front, because one or both were turned round once too often."""
    first = next((c for c in line if c in "()[]{}«»"), "")
    if first and first in ")]}»" and line.find(first.translate(BRACKETS)) > line.find(first):
        return line.translate(BRACKETS)
    if _balanced(line):
        return line
    # An opening bracket touches what follows it, a closing one what comes before it.
    fixed = ""
    for before, c, after in zip(f" {line[:-1]}", line, f"{line[1:]} ", strict=True):
        touches = (before.isalnum() or before in ".%", after.isalnum())
        wrong = c in "([{«" and touches == (True, False) or c in ")]}»" and touches == (False, True)
        fixed += c.translate(BRACKETS) if wrong else c
    return fixed if _balanced(fixed) else line


def _balanced(line: str) -> bool:
    open_now: list[str] = []
    for c in line:
        if c in "([{«":
            open_now.append(c.translate(BRACKETS))
        elif c in ")]}»" and (not open_now or open_now.pop() != c):
            return False
    return not open_now


def _paths(page: pypdfium2.PdfPage) -> Iterator[tuple[object, tuple[float, ...]]]:
    """Every drawn path with the matrix that places it on the page."""

    def walk(count, get, outer: tuple[float, ...], depth: int) -> Iterator:
        for n in range(count):
            item = get(n)
            kind = pdfium.FPDFPageObj_GetType(item)
            if kind not in (pdfium.FPDF_PAGEOBJ_PATH, pdfium.FPDF_PAGEOBJ_FORM):
                continue
            own = pdfium.FS_MATRIX()
            pdfium.FPDFPageObj_GetMatrix(item, own)
            matrix = _times((own.a, own.b, own.c, own.d, own.e, own.f), outer)
            if kind == pdfium.FPDF_PAGEOBJ_PATH:
                yield item, matrix
            elif depth < 5:
                size = pdfium.FPDFFormObj_CountObjects(item)
                inner = lambda k, item=item: pdfium.FPDFFormObj_GetObject(item, k)  # noqa: E731
                yield from walk(size, inner, matrix, depth + 1)

    yield from walk(
        pdfium.FPDFPage_CountObjects(page.raw),
        lambda n: pdfium.FPDFPage_GetObject(page.raw, n),
        (1, 0, 0, 1, 0, 0),
        0,
    )


def _times(m: tuple[float, ...], n: tuple[float, ...]) -> tuple[float, ...]:
    return (
        m[0] * n[0] + m[1] * n[2],
        m[0] * n[1] + m[1] * n[3],
        m[2] * n[0] + m[3] * n[2],
        m[2] * n[1] + m[3] * n[3],
        m[4] * n[0] + m[5] * n[2] + n[4],
        m[4] * n[1] + m[5] * n[3] + n[5],
    )


def _subpaths(path, count: int, m: tuple[float, ...]) -> Iterator[tuple[list, bool]]:
    points: list[tuple[float, float]] = []
    straight = True
    x, y = ctypes.c_float(), ctypes.c_float()
    for n in range(count):
        segment = pdfium.FPDFPath_GetPathSegment(path, n)
        kind = pdfium.FPDFPathSegment_GetType(segment)
        pdfium.FPDFPathSegment_GetPoint(segment, x, y)
        if kind == pdfium.FPDF_SEGMENT_MOVETO and points:
            if len(points) > 1:
                yield points, straight
            points, straight = [], True
        straight = straight and kind != pdfium.FPDF_SEGMENT_BEZIERTO
        points.append(
            (m[0] * x.value + m[2] * y.value + m[4], m[1] * x.value + m[3] * y.value + m[5])
        )
        if pdfium.FPDFPathSegment_GetClose(segment):
            points.append(points[0])
    if len(points) > 1:
        yield points, straight


def _split(across, down) -> Iterator[tuple[list, list]]:
    """Two tables that touch, such as one that reaches down to the footer, share no inner line."""
    ys = _edges([*(y for y, _, _ in across), *(y for _, *ends in down for y in ends)])

    def inner(low: float, high: float) -> list[float]:
        y = (low + high) / 2
        return _edges([x for x, y0, y1 in down if y0 <= y <= y1])[1:-1]

    cuts, above = [ys[-1] + TOUCH], []
    for low, high in reversed(list(_pairs(ys))):
        here = inner(low, high)
        if here and above and not any(abs(a - b) <= SAME_EDGE for a in here for b in above):
            cuts.append(high)
        above = here or above
    cuts.append(ys[0] - TOUCH)
    for high, low in _pairs(cuts):
        h = [rule for rule in across if low - TOUCH <= rule[0] <= high + TOUCH]
        v = [(x, max(y0, low), min(y1, high)) for x, y0, y1 in down]
        v = [rule for rule in v if rule[2] - rule[1] > THIN]
        if h and v:
            yield h, v


def _shade(fills: list[tuple[Box, tuple[int, ...]]], x: float, y: float) -> tuple | None:
    """The background at a point. White counts as none."""
    for (left, bottom, right, top), colour in reversed(fills):
        if left <= x <= right and bottom <= y <= top:
            return None if min(colour) >= 250 else colour
    return None


def _needed(count: int, spans: list[tuple[set[int], bool]]) -> list[int]:
    """Columns, or rows, that some cell has to itself. The others come from edges that do not
    quite line up, such as those of a column header and of the rows below it."""
    kept = set(range(count))
    for n in range(count):
        alone = [text for places, text in spans if places & kept == {n}]
        if not any(alone) and len(kept) > 1:
            # Empty in every row: a real column all the same.
            if alone and not any(n in places and len(places & kept) > 1 for places, _ in spans):
                continue
            kept.discard(n)
    return sorted(kept)


def _around(boxes: Sequence[Box]) -> Box:
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def _merged(rules: list[tuple[float, float, float]]) -> list[tuple[float, float, float]]:
    """Pieces of one line, as many programs draw them, become one."""
    merged: list[tuple[float, float, float]] = []
    levels: list[list[tuple[float, float, float]]] = []
    for rule in sorted(rules):
        if levels and rule[0] - levels[-1][0][0] <= 1.5:
            levels[-1].append(rule)
        else:
            levels.append([rule])
    for level in levels:
        at = statistics.fmean(r[0] for r in level)
        start, end = None, 0.0
        for _, a, b in sorted(level, key=lambda r: r[1]):
            if start is None:
                start, end = a, b
            elif a <= end + TOUCH:
                end = max(end, b)
            else:
                merged.append((at, start, end))
                start, end = a, b
        if start is not None:
            merged.append((at, start, end))
    return merged


def _connected(across, down) -> Iterator[tuple[list, list]]:
    parent = list(range(len(across) + len(down)))

    def top_of(n: int) -> int:
        while parent[n] != n:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n

    for i, (y, x0, x1) in enumerate(across):
        for j, (x, y0, y1) in enumerate(down):
            if x0 - TOUCH <= x <= x1 + TOUCH and y0 - TOUCH <= y <= y1 + TOUCH:
                parent[top_of(len(across) + j)] = top_of(i)
    groups: dict[int, tuple[list, list]] = {}
    for n in range(len(parent)):
        h, v = groups.setdefault(top_of(n), ([], []))
        if n < len(across):
            h.append(across[n])
        else:
            v.append(down[n - len(across)])
    for h, v in groups.values():
        if h and v:
            yield h, v


def _edges(values: list[float]) -> list[float]:
    levels: list[list[float]] = []
    for value in sorted(values):
        if levels and value - levels[-1][-1] <= SAME_EDGE:
            levels[-1].append(value)
        else:
            levels.append([value])
    return [statistics.fmean(level) for level in levels]


def _length(rules, at: float) -> float:
    return sum(r[2] - r[1] for r in rules if abs(r[0] - at) <= SAME_EDGE)


def _pairs(items: Sequence) -> Iterator[tuple]:
    return zip(items, items[1:], strict=False)


def _wall(rules, at: float, through: float) -> bool:
    return any(abs(r[0] - at) <= SAME_EDGE and r[1] <= through <= r[2] for r in rules)


# Pages together


def plain_page(document: pypdfium2.PdfDocument, number: int) -> tuple[str, bool]:
    """The text as PDFium gives it, and whether the page has pictures."""
    page = document[number - 1]
    try:
        text = page.get_textpage()
        try:
            images = next(page.get_objects([pdfium.FPDF_PAGEOBJ_IMAGE]), None) is not None
            return with_hyphens(text.get_text_range()), images
        finally:
            text.close()
    finally:
        page.close()


class Reader:
    """The text of each page of a document, with the help of the pages around it."""

    def __init__(self, document: pypdfium2.PdfDocument) -> None:
        self.document, self.total = document, len(document)
        self._pages: OrderedDict[int, Page] = OrderedDict()
        self._parts: dict[int, _Parts] = {}
        self._rows: dict[int, list[tuple[Head, list[Row]]]] = {}
        self._rest: dict[int, bool] = {}
        self._words: dict[int, frozenset[str]] = {}

    def page(self, number: int) -> Page:
        if number in self._pages:
            self._pages.move_to_end(number)
        else:
            self._pages[number] = Page(self.document, number, self.words)
            while len(self._pages) > KEPT_PAGES:
                self._pages.popitem(last=False)
        return self._pages[number]

    def words(self, number: int) -> frozenset[str]:
        """The words of the pages around this one, except those that a line end may have cut."""
        found: set[str] = set()
        for n in range(max(number - 2, 1), min(number + 2, self.total) + 1):
            if n not in self._words:
                page = self.document[n - 1]
                text = page.get_textpage()
                lines = text.get_text_range().splitlines()
                text.close()
                page.close()
                self._words[n] = frozenset(
                    word.lower()
                    for x in lines
                    for word in WORDS.findall(x)[1 if x[:1].islower() else 0 :]
                )
            found |= self._words[n]
        return frozenset(found)

    def read(self, number: int) -> tuple[str, str, bool]:
        """The page's text, the text left out, and whether it has pictures."""
        page, parts = self.page(number), self.parts(number)
        if not (parts.grids or parts.dropped or page.respelt or page.reordered):
            return with_hyphens(page.plain), "", page.images
        blocks = self._blocks(number)
        owner = {n: k for k, grid in enumerate(parts.grids) for n in grid.owned}
        left_out = {n for line in parts.dropped for n in range(line.start, line.end)}
        titles = {n for g in parts.grids if g.title for n in range(g.title.start, g.title.end)}
        ordered = {x.start: x for x in page.lines if x.start in page.reordered}
        text, done, skipping, until = "", set(), False, 0
        for n in range(len(page.chars)):
            if n < until:
                continue
            if n in owner:
                skipping = True
                if owner[n] not in done:
                    done.add(owner[n])
                    if blocks[owner[n]]:
                        text = "\n\n".join([text.rstrip(), *blocks[owner[n]]]) + "\n\n"
                continue
            if n in left_out or n in titles:
                skipping = True
                continue
            if page.chars[n].isspace() and (skipping or not text):
                # A break belongs to what was left out before it, unless words would merge.
                if "\n" == page.chars[n] and text and not text.endswith("\n"):
                    text += "\n"
                elif text and not text[-1].isspace():
                    text += " "
                continue
            skipping = False
            if n in ordered:
                text += ordered[n].text
                until = ordered[n].end
                continue
            text += page.chars[n]
        return (
            with_hyphens(text).strip(),
            with_hyphens("\n".join(line.text for line in parts.dropped)),
            page.images,
        )

    # What is on a page besides running text

    def parts(self, number: int) -> "_Parts":
        if number not in self._parts:
            self._parts[number] = _find_parts(self, number)
        return self._parts[number]

    def _continues(self, number: int) -> bool:
        """The page begins with a table that ended the page before."""
        if number <= 1:
            return False
        here, before = self.parts(number), self.parts(number - 1)
        if not (here.grids and before.grids and here.starts and before.ends):
            return False
        return before.grids[-1].goes_on_in(here.grids[0])

    def _heads(self, number: int) -> list[tuple[Head, list[Row]]]:
        """Each table of the page with its headers, also those printed on an earlier page."""
        first = number
        while first not in self._rows and number - first < MAX_BACK and self._continues(first):
            first -= 1
        for n in range(first, number + 1):
            if n in self._rows:
                continue
            found = []
            for k, grid in enumerate(self.parts(n).grids):
                rows = [row for row in grid.rows if any(row.texts)]
                if k == 0 and n - 1 in self._rows and self._continues(n):
                    head, last = self._rows[n - 1][-1][0], self._last_row(n - 1)
                    rows = tables.without_repeated_head(rows, head)
                    rows = _filled(rows, last, self.parts(n - 1).grids[-1].tall)
                elif k and grid.follows and found:
                    head, above = found[-1]
                    rows = tables.without_repeated_head(rows, head)
                    rows = _filled(rows, above[-1] if above else None, set())
                elif k == 0 and self._continues(n):
                    # Too far from its beginning to know: claim nothing.
                    head = Head()
                else:
                    head, rows = tables.split_head(rows, self._title(n, grid))
                found.append((head, rows))
            self._rows[n] = found
        return self._rows[number]

    def _last_row(self, number: int) -> Row | None:
        rows = self._rows[number][-1][1]
        return rows[-1] if rows else None

    def _title(self, number: int, grid: Grid) -> str:
        if grid.title:
            return grid.title.text
        parts = self.parts(number)
        above = [line for line in parts.body if line.box[1] >= grid.box[3] - 1]
        for line in reversed(above):
            if line.bold and is_heading(line.text):
                return line.text
        if number > 1 and not above:
            for line in reversed(self.parts(number - 1).body):
                if line.bold and is_heading(line.text):
                    return line.text
        return ""

    def _blocks(self, number: int) -> list[list[str]]:
        heads = self._heads(number)
        found = []
        for k, (head, rows) in enumerate(heads):
            rows = list(rows)
            if k == 0 and self._is_rest(number):
                rows = rows[1:]
            if k == len(heads) - 1 and rows:
                after = number + 1
                while after <= self.total and self._continues(after) and self._is_rest(after):
                    rest = self._heads(after)[0][1]
                    joined = [
                        f"{a} {b}".strip()
                        for a, b in zip(rows[-1].texts, self._printed(after)[0].texts, strict=True)
                    ]
                    rows[-1] = tables.with_text(rows[-1], joined)
                    if len(rest) > 1:
                        break
                    after += 1
            found.append(tables.write(head, rows))
        return found

    def _printed(self, number: int) -> list[Row]:
        """The rows of the first table as they stand on this page, without its headers."""
        grid = self.parts(number).grids[0]
        rows = [row for row in grid.rows if any(row.texts)]
        return tables.without_repeated_head(rows, self._heads(number)[0][0])

    def _is_rest(self, number: int) -> bool:
        """The page begins with the second half of the row that ended the page before.

        Then some cell is empty that has text in every other row, because it had ended already.
        That must be the name of the row, or else each cell that goes on had reached the bottom."""
        if number not in self._rest:
            self._rest[number] = self._continues(number) and self._reads_on(number)
        return self._rest[number]

    def _reads_on(self, number: int) -> bool:
        self._heads(number)
        if number - 1 not in self._rows:
            return False
        before, last = self.parts(number - 1).grids[-1], self._last_row(number - 1)
        printed = self._printed(number)
        if last is None or not printed:
            return False
        rows = self._rows[number - 1][-1][1]
        if len(self._rows[number - 1]) == 1 and self._is_rest(number - 1):
            rows = rows[1:]
        columns = range(len(last.texts))
        always = [
            c
            for c in columns
            if c not in before.tall and len(rows) > 1 and all(row.texts[c] for row in rows)
        ]
        first = printed[0].texts
        if not any(first[c] == "" for c in always):
            return False
        if 0 in always and not first[0]:
            return True
        lows = next(
            low
            for row, low in zip(reversed(before.rows), reversed(before.lows), strict=True)
            if any(row.texts)
        )
        bottom = min(low for low in lows if low is not None)
        return all(
            lows[c] is not None and lows[c] - bottom <= before.height * 1.3
            for c in columns
            if first[c]
        )


@dataclass
class _Parts:
    grids: list[Grid]
    # Lines outside the tables that are kept, and lines that are left out.
    body: list[Line]
    dropped: list[Line]
    # Nothing but headers and footers stands before the first table, and after the last one.
    starts: bool
    ends: bool


def _filled(rows: list[Row], last: Row | None, tall: set[int]) -> list[Row]:
    """The text of a tall cell stands only on the page where the cell begins."""
    if last is None or not rows:
        return rows
    texts = {
        rows[0].cells[c]: last.texts[c]
        for c in range(len(rows[0].texts))
        if not rows[0].texts[c] and (c in tall or c == 0) and last.texts[c]
    }
    return [
        tables.with_text(
            row, [text or texts.get(c, "") for c, text in zip(row.cells, row.texts, strict=True)]
        )
        for row in rows
    ]


def _find_parts(reader: Reader, number: int) -> _Parts:
    page = reader.page(number)
    running, first_time = _running(reader, page)
    grids = [g for g in page.grids if id(g) not in running]
    dropped = [x for x in page.lines if id(x) in running and id(x) not in first_time]
    for grid in page.grids:
        if id(grid) in running and id(grid) not in first_time:
            text = " ".join(t for row in grid.rows for t in row.distinct())
            dropped.append(Line(grid.start, max(grid.owned) + 1, text, grid.box))
        elif id(grid) in running:
            grids.append(grid)
    lines = [x for x in page.lines if id(x) not in running]
    for row in page.single_rows:
        inside = [x for x in lines if x.start in row.owned]
        if inside and (
            row.follows
            or any(row.goes_on_in(g) for g in _on(reader, number + 1))
            or any(g.goes_on_in(row) for g in _on(reader, number - 1))
        ):
            grids.append(row)
            lines = [x for x in lines if x not in inside]
    contents = _contents(reader, page, lines)
    dropped += contents
    lines = [x for x in lines if x not in contents]
    loose, lines = _aligned(page, lines)
    grids = sorted([*grids, *loose], key=lambda g: -g.box[3])
    for grid in grids:
        above = [x for x in lines if x.box[1] >= grid.box[3] - 1]
        nearest = min(above, key=lambda x: x.box[1], default=None)
        if (
            nearest
            and is_heading(nearest.text)
            and len(nearest.text) > 1
            and nearest.box[1] - grid.box[3] < 3 * page.height
            and not any(grid.box[3] <= g.box[3] <= nearest.box[1] for g in grids if g is not grid)
        ):
            grid.title = nearest
    titles = [g.title for g in grids]
    body = sorted(lines, key=lambda x: -x.box[3])
    kept = [x for x in body if x not in titles or x.bold]
    real = [g for g in grids if id(g) not in running]
    tops, bottoms = [x.box[1] for x in body], [x.box[3] for x in body]
    starts = bool(real) and not any(y >= real[0].box[3] - 1 for y in tops)
    ends = bool(real) and not any(y <= real[-1].box[1] + 1 for y in bottoms)
    if real and len(real) != len(grids):
        grids = sorted(real, key=lambda g: -g.box[3])
        # A header or footer table on its first page is kept as plain text.
    return _Parts(grids, kept, dropped, starts, ends)


def _on(reader: Reader, number: int) -> list[Grid]:
    return reader.page(number).grids if 1 <= number <= reader.total else []


# Headers and footers


def _running(reader: Reader, page: Page) -> tuple[set[int], set[int]]:
    """What stands at the same place on a page nearby, with the same text or with numbers that
    count the pages. And which of it no earlier page has."""
    running: set[int] = set()
    first_time: set[int] = set()
    depth = (page.ceiling - page.floor) * MARGIN
    items: list[Line | Grid] = [*page.lines, *page.grids]
    others = [n for d in NEIGHBOURS if 1 <= (n := page.number + d) <= reader.total]

    def repeated(item: Line | Grid) -> list[int]:
        return [n for n in others if _same(item, page, reader.page(n), reader.total)]

    for from_top in (True, False):
        edge = 3 if from_top else 1
        for item in sorted(items, key=lambda x: -x.box[edge] if from_top else x.box[edge]):
            inside = (
                page.ceiling - item.box[1] <= depth
                if from_top
                else item.box[3] - page.floor <= depth
            )
            if not inside and isinstance(item, Line):
                break
            found = repeated(item)
            if not found:
                break
            running.add(id(item))
            if min(found) > page.number and not _known(reader, page, item):
                first_time.add(id(item))
    return running, first_time


def _known(reader: Reader, page: Page, item: Line | Grid) -> bool:
    """The page before has it too, a little higher or lower."""
    if page.number == 1:
        return False
    before = reader.page(page.number - 1)
    shape = NUMBER.sub("#", item.text)
    return any(NUMBER.sub("#", x.text) == shape for x in (*before.lines, *before.grids))


def _same(item: Line | Grid, page: Page, other: Page, total: int) -> bool:
    """A number may differ only if it counts the pages. "Invoice 1001" and "Invoice 1002", each
    on a page of its own, are not a header."""
    distance = other.number - page.number
    if isinstance(item, Line):
        text = item.text
        candidates = [(x.box, x.text) for x in other.lines]
    else:
        text = item.text
        candidates = [
            (g.box, g.text)
            for g in other.grids
            if g.goes_on_in(item) and len(g.rows) == len(item.rows)
        ]
    shape, numbers = NUMBER.sub("#", text), [int(x) for x in NUMBER.findall(text)]
    if not shape:
        return False
    for box, found in candidates:
        if abs(box[1] - item.box[1]) > 2.5 or abs(box[3] - item.box[3]) > 4:
            continue
        near = (box[0] - item.box[0], box[2] - item.box[2])
        if min(abs(near[0]), abs(near[1]), abs(sum(near) / 2)) > 3:
            continue
        if NUMBER.sub("#", found) != shape:
            continue
        theirs = [int(x) for x in NUMBER.findall(found)]
        pairs = zip(numbers, theirs, strict=True)
        if all(a == b or b - a == distance and max(a, b) <= total for a, b in pairs):
            return True
    return False


# Contents pages


def _entry(line: Line) -> int | None:
    """The page number of a line of a contents page."""
    parts = [part.strip() for part in LEADER.split(line.text)]
    ends = [part for part in (parts[-1], parts[0]) if part.isdecimal()] if len(parts) > 1 else []
    return int(ends[0]) if ends else None


def _contents(reader: Reader, page: Page, lines: list[Line]) -> list[Line]:
    """Leader dots with numbers that never go down and that are pages of this document. A price
    list has leader dots as well, but not such numbers."""
    entries = [(line, number) for line in lines if (number := _entry(line)) is not None]
    numbers = [n for _, n in entries]
    for d in (-1, 1):
        if len(entries) and len(entries) < MIN_CONTENTS and 1 <= page.number + d <= reader.total:
            near = [n for x in reader.page(page.number + d).lines if (n := _entry(x)) is not None]
            numbers = [*near, *numbers] if d < 0 else [*numbers, *near]
    rising = all(a <= b for a, b in zip(numbers, numbers[1:], strict=False))
    if len(numbers) < MIN_CONTENTS or not rising or numbers[-1] > reader.total:
        return []
    found = [line for line, _ in entries]
    top = max(line.box[3] for line in found)
    above = [x for x in lines if x.box[1] >= top - 1]
    title = min(above, key=lambda x: x.box[1], default=None)
    return [title, *found] if title and is_heading(title.text) else found


# Tables without ruling lines


def _aligned(page: Page, lines: list[Line]) -> tuple[list[Grid], list[Line]]:
    """Rows whose cells stand below one another with a free strip between the columns.

    Files give the cells of such a table row by row, so a cell further to the front than the one
    before it begins a new row, also where cells have several lines. Text in two columns is given
    column by column: no line then has two pieces, and it is never taken for a table."""
    grids: list[Grid] = []
    run: list[Line] = []
    columns: list[list[float]] = []
    for line in [*sorted(lines, key=lambda x: x.start), None]:
        fitted = _fit(columns, line, page) if line and run else None
        if fitted and _near(run, line, page.height):
            columns = fitted
            run.append(line)
            continue
        grid = _by_columns(page, run, columns)
        if grid:
            grids.append(grid)
        run, columns = [], []
        if line and len(line.pieces) > 1:
            run = [line]
            columns = _fit([], line, page) or []
            if len(columns) < 2:
                run, columns = [], []
    owned = {n for grid in grids for n in grid.owned}
    return grids, [line for line in lines if line.start not in owned]


def _fit(columns: list[list[float]], line: Line, page: Page) -> list[list[float]] | None:
    """The columns with this line in them, or None where the line goes across them."""
    spans = [list(column) for column in columns]
    for chars, _ in line.pieces:
        box = _around([page.boxes[n] for n in chars])
        spans.append([box[0], box[2]])
    merged: list[list[float]] = []
    for left, right in sorted(spans):
        if merged and left - merged[-1][1] < COLUMN_GAP[1]:
            merged[-1][1] = max(merged[-1][1], right)
        else:
            merged.append([left, right])
    return merged if len(merged) >= len(columns) else None


def _near(run: list[Line], line: Line, height: float) -> bool:
    """Below the lowest cell so far, or back up beside a cell of several lines."""
    lowest = min(x.box[1] for x in run[-MAX_ROW_LINES:])
    return lowest - line.box[3] < 3 * height and line.box[1] - run[-1].box[3] < 12 * height


def _without_text_below(run: list[Line], columns: list[list[float]], height: float) -> list[Line]:
    """The last row may end with lines of one cell. A line that stands below it is other text."""
    last = max((n for n, line in enumerate(run) if len(line.pieces) > 1), default=-1)
    end = last + 1
    for n in range(last + 1, len(run)):
        line, above = run[n], run[n - 1]
        beside = line.box[3] > run[last].box[1]
        goes_on = above.box[1] - line.box[3] < 0.5 * height
        if not beside and not (goes_on and line.box[0] > columns[0][1]):
            break
        end = n + 1
    return run[:end]


def _stacked(boxes: Sequence[Box | None], chars: list[int]) -> list[list[int]]:
    """The printed lines of a cell, from top to bottom."""
    rows: list[list[int]] = []
    for n in sorted(chars, key=lambda k: -(boxes[k][1] + boxes[k][3])):
        if rows and _beside(_around([boxes[k] for k in rows[-1]]), boxes[n]):
            rows[-1].append(n)
        else:
            rows.append([n])
    return [sorted(row) for row in rows]


def _in_line(boxes: Sequence[Box]) -> bool:
    """Cells of a column begin, end or are centred at one place. Words of justified text do not."""
    for place in (lambda b: b[0], lambda b: b[2], lambda b: (b[0] + b[2]) / 2):
        middle = statistics.median(place(b) for b in boxes)
        if sum(abs(place(b) - middle) <= SAME_EDGE for b in boxes) * 3 >= 2 * len(boxes):
            return True
    return False


def _beside(a: Box, b: Box) -> bool:
    return min(a[3], b[3]) - max(a[1], b[1]) > 0.5 * min(a[3] - a[1], b[3] - b[1])


def _by_columns(page: Page, run: list[Line], columns: list[list[float]]) -> Grid | None:
    run = _without_text_below(run, columns, page.height)
    if len(run) < MIN_ROWS or len(columns) < 2:
        return None
    letters = [c for line in run for c in line.text]
    rtl = len(ARABIC.findall("".join(letters))) * 2 > sum(c.isalpha() for c in letters)
    if rtl:
        columns = columns[::-1]
    cells: list[dict[int, tuple[str, Box, Look]]] = []
    at, owned = -1, set()
    for line in run:
        placed = []
        for chars, look in line.pieces:
            box = _around([page.boxes[n] for n in chars])
            c = next(k for k, (a, b) in enumerate(columns) if a <= box[0] and box[2] <= b)
            placed.append((c, tables.clean(page.printed(chars, rtl)), box, look))
            owned.update(chars)
        for c, text, box, look in sorted(placed, key=lambda piece: piece[0]):
            above = cells[-1].get(c) if cells else None
            goes_on = above and c == at and above[1][1] - box[3] < page.height
            if not cells or c < at or c == at and not goes_on:
                cells.append({})
                above = None
            elif not above and box[3] < min(b[1] for _, b, _ in cells[-1].values()):
                # Below the whole row: a row whose first cells are empty.
                cells.append({})
            if above:
                text, look = f"{above[0]} {text}", above[2]
                box = _around([above[1], box])
            cells[-1][c] = (text, box, look)
            at = c
    rows, lows = [], []
    count = range(len(columns))
    for number, row in enumerate(cells):
        looks = [look for _, _, look in row.values()]
        colours = frozenset(c for look in looks for c in look.colour)
        look = Look(all(x.bold for x in looks), colours)
        texts = tuple(row[c][0] if c in row else "" for c in count)
        rows.append(Row(texts, tuple((number, c) for c in count), look))
        lows.append([row[c][1][1] if c in row else None for c in count])
    # Every row has a name, except the rest of one from the page before, and most have a value.
    # Long texts side by side are not a table, and neither is a list.
    named = all(row.texts[0] for row in rows[1:])
    full = sum(bool(text) for row in rows for text in row.texts)
    long = all(statistics.median(len(row.texts[c]) for row in rows) > 35 for c in count)
    listed = len(columns) == 2 and all(MARKER.fullmatch(row.texts[0]) for row in rows)
    if len(rows) < MIN_ROWS or not named or listed or long or full * 4 < 3 * len(rows) * len(count):
        return None
    loose = sum(not _in_line([row[c][1] for row in cells if c in row]) for c in count)
    if loose * 3 > len(count):
        return None
    side = 1 if rtl else 0
    edges = [column[side] for column in columns]
    edges.append(edges[-1])
    box = _around([line.box for line in run])
    return Grid(box, edges, edges, rows, min(owned), rtl, owned, lows, page.height)
