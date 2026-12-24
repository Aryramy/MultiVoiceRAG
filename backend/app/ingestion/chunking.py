"""Cuts a page into passages of whole paragraphs. A heading starts a new passage and stays with the
text below it. A passage never crosses a page, so every batch of pages can be redone on its own.

Breaks, in order of preference:
1. A paragraph break: a blank line.
2. A line break, on a page without blank lines (Word files) or in a paragraph that is too long.
   A printed line is not a paragraph: where the lines are wrapped (PDF), they are joined first.
3. A sentence end, with some overlap, for a paragraph that is still too long.
4. A line, a word, and at last a hard cut, for a sentence that is too long.

Rows of a table (app.ingestion.tables) are one paragraph with the title above them, and are never
cut, so no value is parted from its row.

Sizes are in characters, set low on purpose: Arabic text needs two to three times as many tokens
as English for the same length, and must still fit embedding models with 512-token limits.
"""

import re
from dataclasses import dataclass

MAX_CHARS = 700
OVERLAP_CHARS = 120
# Anything shorter is joined to what follows it, so it never takes a search result of its own.
MIN_CHARS = 120
MAX_HEADING = 80
# Lines are taken as wrapped when most of them are this long and stop in mid-sentence.
WRAPPED_LINE = (40, 200)

BLANK_LINE = re.compile(r"\n[^\S\n]*\n\s*")
LINE_BREAK = re.compile(r"\n\s*")
# Ends a sentence when followed by a space. "3.5" and "example.com" are not cut.
SENTENCE_BREAK = re.compile(r"(?<=[.!?؟۔…])\s+|(?<=[؛;:])\s+(?=\S)")
WORD = re.compile(r"\S+\s*")
SENTENCE_ENDS = ".!?؟۔…"
OPEN_ENDS = ":؛;,،"
LIST_ITEM = re.compile(r"[-*•▪◦–]\s|[(]?[\d٠-٩]{1,3}[.)-]\s|[(]?\w[)]\s")
TABLE = re.compile(r"(?:[^|\n][^\n]*\n)?(?:\|[^\n]*\|(?:\n|$))+")
# A line drawn with signs, above or below a heading.
RULE = re.compile(r"[=\-_*~]{3,}")

Span = tuple[int, int]


@dataclass(frozen=True)
class Passage:
    ordinal: int
    text: str


def passages(text: str) -> list[Passage]:
    """The original text of each passage, unchanged apart from surrounding spaces."""
    return [Passage(n, text[a:b]) for n, (a, b) in enumerate(_cut(text))]


def _cut(text: str) -> list[Span]:
    blocks, tables = _blocks(text)
    headings = _headings(text, blocks)
    done: list[Span] = []
    current: Span | None = None
    # The passage so far may not stand alone: it is very short, or ends with a heading.
    waiting = False
    for (a, b), heading in zip(blocks, headings, strict=True):
        if (a, b) in tables:
            if current and b - current[0] > MAX_CHARS:
                done.append(_with_company(text, done, current, tables) if waiting else current)
                current = None
            current, waiting = (current[0] if current else a, b), False
            continue
        if current and not waiting and (heading or b - current[0] > MAX_CHARS):
            done.append(current)
            current = None
        current = (current[0] if current else a, b)
        if b - current[0] > MAX_CHARS:
            *whole, current = _pack(_sentences(text, *current))
            done.extend(whole)
        waiting = heading or current[1] - current[0] < MIN_CHARS
    if current:
        done.append(_with_company(text, done, current, tables) if waiting else current)
    return done


def _blocks(text: str) -> tuple[list[Span], set[Span]]:
    """The paragraphs of the page, and which of them are rows of a table."""
    blocks: list[Span] = []
    tables: set[Span] = set()
    start = 0
    for a, b in _split(text, 0, len(text), BLANK_LINE):
        if b - a <= MAX_CHARS and TABLE.fullmatch(text, a, b):
            blocks += _paragraphs(text, start, a)
            blocks.append((a, b))
            tables.add((a, b))
            start = b
    return blocks + _paragraphs(text, start, len(text)), tables


def _with_company(text: str, done: list[Span], last: Span, tables: set[Span]) -> Span:
    """A short end of the page: part of the passage before it, or else repeats its last sentence."""
    if not done:
        return last
    before = done[-1]
    if last[1] - before[0] <= MAX_CHARS:
        done.pop()
        return before[0], last[1]
    units = _lines if any(b == before[1] for _, b in tables) else _sentences
    start = min(units(text, *before)[-1][0], last[0])
    return (start, last[1]) if last[1] - start <= MAX_CHARS else last


# Paragraphs


def _paragraphs(text: str, start: int, end: int) -> list[Span]:
    blocks = _split(text, start, end, BLANK_LINE)
    if not blocks:
        return []
    if len(blocks) == 1:
        return _lines(text, *blocks[0])
    blocks = _unwrap(text, blocks)
    # A long block of short lines, such as a list, is cut between its lines.
    return [
        part for a, b in blocks for part in (_lines(text, a, b) if b - a > MAX_CHARS else [(a, b)])
    ]


def _lines(text: str, start: int, end: int) -> list[Span]:
    return _unwrap(text, _split(text, start, end, LINE_BREAK))


def _split(text: str, start: int, end: int, at: re.Pattern) -> list[Span]:
    spans = []
    for gap in at.finditer(text, start, end):
        spans.append(_trim(text, start, gap.start()))
        start = gap.end()
    spans.append(_trim(text, start, end))
    return [(a, b) for a, b in spans if a < b]


def _trim(text: str, start: int, end: int) -> Span:
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def _unwrap(text: str, lines: list[Span]) -> list[Span]:
    """Joins printed lines into paragraphs. Lines that are paragraphs already stay as they are."""
    sizes = sorted(b - a for a, b in lines)
    shortest, longest = WRAPPED_LINE
    broken = sum(b - a >= shortest and text[b - 1] not in SENTENCE_ENDS for a, b in lines)
    if broken < 2 or broken * 2 < len(lines) or sizes[-1] > longest:
        return lines
    width = sizes[len(sizes) * 9 // 10]
    joined: list[Span] = []
    ended = headed = False
    for a, b in lines:
        line, short = text[a:b], b - a < 0.8 * width
        closes = line[-1] in SENTENCE_ENDS
        # A heading is much shorter than the lines around it, and follows a finished sentence.
        starts = not joined or headed or text[joined[-1][1] - 1] in SENTENCE_ENDS
        heading = starts and b - a < 0.6 * width and is_heading(line)
        if not joined or ended or heading or line.startswith("#") or LIST_ITEM.match(line):
            joined.append((a, b))
        else:
            joined[-1] = (joined[-1][0], b)
        ended, headed = heading or (closes and short), heading
    return joined


# Headings


def is_heading(paragraph: str) -> bool:
    """One short line that does not end like a sentence and is not a list item, or a Markdown
    heading. Lines drawn with signs above and below it do not count."""
    lines = [x.strip() for x in paragraph.splitlines() if not RULE.fullmatch(x.strip())]
    if len(lines) != 1 or not lines[0]:
        return False
    line = lines[0]
    if line.startswith("#"):
        return True
    return (
        len(line) <= MAX_HEADING
        and line[-1] not in SENTENCE_ENDS + OPEN_ENDS
        and line[0] not in "-*•▪◦–|"
    )


def _headings(text: str, blocks: list[Span]) -> list[bool]:
    """Short lines after a line that ends with a colon are the items it announces, up to a line
    that is clearly a heading."""
    found, listing = [], False
    for a, b in blocks:
        block = text[a:b]
        heading = is_heading(block)
        if heading and listing and not (block.startswith("#") or block.isupper()):
            heading = False
        elif block[-1] in ":：":
            listing = True
        else:
            listing = False
        found.append(heading)
    return found


# Long paragraphs


def _sentences(text: str, start: int, end: int) -> list[Span]:
    units = []
    for a, b in _split(text, start, end, SENTENCE_BREAK):
        if b - a <= MAX_CHARS:
            units.append((a, b))
            continue
        for line in _split(text, a, b, LINE_BREAK):
            units.extend(_fit(text, *line))
    return units


def _fit(text: str, start: int, end: int) -> list[Span]:
    """One line; split at words, or hard as a last resort, if too long."""
    if end - start <= MAX_CHARS:
        return [(start, end)]
    pieces = []
    for word in WORD.finditer(text, start, end):
        a, b = _trim(text, word.start(), word.end())
        pieces.extend((x, min(x + MAX_CHARS, b)) for x in range(a, b, MAX_CHARS))
    return pieces


def _pack(units: list[Span]) -> list[Span]:
    chunks: list[Span] = []
    current: list[Span] = []
    for unit in units:
        if current and unit[1] - current[0][0] > MAX_CHARS:
            chunks.append((current[0][0], current[-1][1]))
            # Repeat the last units of the passage, never all of it, so the next one moves on.
            kept: list[Span] = []
            for earlier in reversed(current[1:]):
                if current[-1][1] - earlier[0] > OVERLAP_CHARS:
                    break
                kept.insert(0, earlier)
            fits = kept and unit[1] - kept[0][0] <= MAX_CHARS
            current = kept if fits else []
        current.append(unit)
    if current:
        chunks.append((current[0][0], current[-1][1]))
    return chunks
