"""Ways to cut a document into passages, and to choose the ones the model is given. Test only: the
app still uses app.ingestion.chunking and app.rag.evidence.

Paragraph cutting: a passage is whole paragraphs, and a heading starts a new one. Only a paragraph
longer than the limit is cut at sentences, as the app does today. A paragraph ends at a blank
line; a page without blank lines (a Word file) has one paragraph on each line. A PDF has a line
break at every printed line, so there this cuts much as today.

Neighbours: when one of the best passages ends or starts in the middle of a paragraph, the passage
that holds the rest is added. It must be in the same version, page and section, not be there
already, and pass the same evidence and injection checks as every other passage.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass

from app.adapters.embedding_models import GroundingThresholds
from app.ingestion.chunking import MAX_CHARS, Passage, Span, _pack, _units

BLANK = re.compile(r"\n[ \t]*\n\s*")
LINE = re.compile(r"\n\s*")
RULE = re.compile(r"^[=\-_*~]{3,}$")
MAX_HEADING = 80


def paragraphs(text: str) -> list[Span]:
    spans, start = [], 0
    for gap in (BLANK if BLANK.search(text.strip()) else LINE).finditer(text):
        spans.append((start, gap.start()))
        start = gap.end()
    spans.append((start, len(text)))
    trimmed = []
    for a, b in spans:
        while a < b and text[a].isspace():
            a += 1
        while b > a and text[b - 1].isspace():
            b -= 1
        if a < b:
            trimmed.append((a, b))
    return trimmed


def is_heading(paragraph: str) -> bool:
    """One short line that does not end like a sentence, or a Markdown heading. Lines drawn with
    signs above and below it do not count."""
    lines = [x.strip() for x in paragraph.splitlines() if not RULE.match(x.strip())]
    if len(lines) != 1:
        return False
    line = lines[0]
    return line.startswith("#") or (len(line) <= MAX_HEADING and line[-1] not in ".!?؟:؛;,،…")


def paragraph_passages(text: str) -> list[Passage]:
    chunks: list[Span] = []
    current: list[Span] = []

    def close() -> None:
        if current:
            chunks.append((current[0][0], current[-1][1]))
            current.clear()

    for a, b in paragraphs(text):
        heading = is_heading(text[a:b])
        after_heading = bool(current) and all(is_heading(text[x:y]) for x, y in current)
        if heading and not after_heading:
            close()
        if current and b - current[0][0] > MAX_CHARS:
            close()
        if b - a > MAX_CHARS:
            chunks.extend((a + x, a + y) for x, y in _pack(_units(text[a:b])))
        else:
            current.append((a, b))
    close()
    return [Passage(n, text[a:b]) for n, (a, b) in enumerate(chunks)]


# Choosing


@dataclass(frozen=True)
class Found:
    """One passage of the ranking, with what the choice needs to know about it."""

    key: str
    version: str
    page: int
    ordinal: int
    text: str
    score: float
    dense: float
    coverage: float
    flagged: bool
    # The section it starts in and the one it ends in, and whether each end cuts a paragraph.
    starts_in: str = ""
    ends_in: str = ""
    cut_start: bool = False
    cut_end: bool = False


def counts(p: Found, limits: GroundingThresholds) -> bool:
    """The app's evidence and injection checks (app.rag.evidence.select)."""
    return not p.flagged and (
        p.dense >= limits.min_dense
        or (p.dense >= limits.min_dense_with_words and p.coverage >= limits.min_coverage)
    )


Choice = Callable[[list[Found], GroundingThresholds], list[Found]]


def fixed(n: int) -> Choice:
    return lambda ranked, limits: [p for p in ranked[: max(n, 12)] if counts(p, limits)][:n]


def gated(n: int, within: float, base: int = 6) -> Choice:
    """The best `base`, then up to `n` that score within `within` of the best one."""

    def choose(ranked, limits):
        usable = fixed(n)(ranked, limits)
        return usable[:base] + [p for p in usable[base:] if p.score >= usable[0].score - within]

    return choose


def neighbours(seeds: int, most: int = 8, base: int = 6, same_section: bool = False) -> Choice:
    """The best `base`, then what continues the best `seeds` of them. With `same_section` the next
    passage of the section is added even when no paragraph is cut, for paragraph cutting."""

    def choose(ranked, limits):
        given = fixed(base)(ranked, limits)
        at = {(p.version, p.page, p.ordinal): p for p in ranked}
        for seed in given[:seeds]:
            after = at.get((seed.version, seed.page, seed.ordinal + 1))
            before = at.get((seed.version, seed.page, seed.ordinal - 1))
            for near, wanted, joined in (
                (after, seed.cut_end or same_section, after and after.starts_in == seed.ends_in),
                (before, seed.cut_start, before and before.ends_in == seed.starts_in),
            ):
                known = {p.key for p in given}
                if (
                    near
                    and wanted
                    and joined
                    and near.key not in known
                    and counts(near, limits)
                    and len(given) < most
                ):
                    given = [*given, near]
        return given

    return choose


def place(page_text: str, passage: str, start: int = 0) -> dict:
    """Where a passage lies in its page: its sections and whether its ends cut a paragraph."""
    a = page_text.index(passage, start)
    b = a + len(passage)
    blocks = paragraphs(page_text)
    heads = [(x, page_text[x:y]) for x, y in blocks if is_heading(page_text[x:y])]

    def section(at: int) -> str:
        return next((title for x, title in reversed(heads) if x <= at), "")

    return {
        "starts_in": section(a),
        "ends_in": section(b - 1),
        "cut_start": any(x < a < y for x, y in blocks),
        "cut_end": any(x < b < y for x, y in blocks),
    }


GATE = 0.05
# Fixed before the first ranking. The first is what the app does today.
OPTIONS: dict[str, tuple[str, Choice]] = {
    "fixed 6": ("sentences", fixed(6)),
    "fixed 8": ("sentences", fixed(8)),
    "gate up to 10": ("sentences", gated(10, GATE)),
    "neighbours of top 1": ("sentences", neighbours(1)),
    "neighbours of top 3": ("sentences", neighbours(3)),
    "paragraphs, fixed 6": ("paragraphs", fixed(6)),
    "paragraphs + neighbour of top 1": ("paragraphs", neighbours(1, same_section=True)),
}
