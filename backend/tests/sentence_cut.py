"""How the app cut pages before paragraph cutting (F029). Kept for comparison only.

Cuts a page into overlapping passages at sentence breaks, or at word breaks for very long
sentences. A passage never crosses a page, so every batch of pages can be redone on its own.

Sizes are in characters, set low on purpose: Arabic text needs two to three times as many tokens
as English for the same length, and must still fit embedding models with 512-token limits.
"""

import re
from dataclasses import dataclass

MAX_CHARS = 700
OVERLAP_CHARS = 120
# Ends a sentence when followed by a space. "3.5" and "example.com" are not cut.
SENTENCE_BREAK = re.compile(r"(?<=[.!?؟۔…])\s+|(?<=[؛;:])\s+(?=\S)|\n+")
WORD = re.compile(r"\S+\s*")

Span = tuple[int, int]


@dataclass(frozen=True)
class Passage:
    ordinal: int
    text: str


def passages(text: str) -> list[Passage]:
    """The original text of each passage, unchanged apart from surrounding spaces."""
    spans = _pack(_units(text))
    return [Passage(n, text[a:b]) for n, (a, b) in enumerate(spans)]


def _units(text: str) -> list[Span]:
    units, start = [], 0
    for match in SENTENCE_BREAK.finditer(text):
        units.extend(_fit(text, start, match.start()))
        start = match.end()
    units.extend(_fit(text, start, len(text)))
    return units


def _fit(text: str, start: int, end: int) -> list[Span]:
    """One sentence, trimmed; split at words, or hard as a last resort, if too long."""
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    if start == end:
        return []
    if end - start <= MAX_CHARS:
        return [(start, end)]
    pieces = []
    for word in WORD.finditer(text, start, end):
        a, b = word.start(), word.end()
        while b > a and text[b - 1].isspace():
            b -= 1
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
