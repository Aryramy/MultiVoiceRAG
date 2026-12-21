"""Cuts a streamed answer into sentences, so each can be checked before it is sent.

A sentence ends at a line break, or at `.`, `!`, `?`, `؟`, `۔` or `…` followed by a space. It does
not end inside a decimal (3.5, ٣٫٥), after a single letter (J. Smith, د. أحمد), after a known
abbreviation (e.g., Dr., No.) or after a list number at the start of a line (1. ). Citation marks
that follow the full stop, as in "opens at 8. [2]", belong to the sentence before them.

While the text is still arriving, a possible end is only taken once the next word has begun, so
a citation mark that is still on its way is not cut off.
"""

import re

TERMINATORS = ".!?؟۔…"
CLOSERS = ")\"'”’»"
ABBREVIATIONS = {
    "e.g",
    "i.e",
    "dr",
    "mr",
    "mrs",
    "ms",
    "prof",
    "no",
    "nos",
    "vs",
    "st",
    "approx",
    "fig",
    "ref",
    "inc",
    "ltd",
    "co",
    "hr",
    "min",
    "ext",
    "tel",
    "ق.م",
}
MARKS = re.compile(r"(?:\s*\[\d+(?:\s*,\s*\d+)*\])+")
# A mark that is still arriving: "[", "[1", "[1, 2" at the very end.
PARTIAL_MARK = re.compile(r"\s*(?:\[\d+(?:\s*,\s*\d+)*\]\s*)*\[[\d,\s]*$")
MAX_SENTENCE = 1500


def _token_before(text: str, dot: int) -> str:
    start = dot
    while start > 0 and not text[start - 1].isspace():
        start -= 1
    return text[start:dot]


def _is_end(text: str, index: int) -> bool:
    """May the terminator at `index` end a sentence (ignoring what follows it)?"""
    if text[index] != ".":
        return True
    token = _token_before(text, index).strip("(\"'“‘«").casefold()
    if not token:
        return True
    if token in ABBREVIATIONS:
        return False
    if len(token) == 1 and token.isalpha():
        return False
    if token.isdigit():
        line_start = text.rfind("\n", 0, index) + 1
        if not text[line_start : index - len(token)].strip():
            return False
    return True


def _boundary(text: str, final: bool) -> int | None:
    """Where the first complete sentence ends, or None if it has not ended yet."""
    for index, char in enumerate(text):
        if char == "\n":
            return index
        if char not in TERMINATORS or not _is_end(text, index):
            continue
        after = index + 1
        while after < len(text) and text[after] in TERMINATORS + CLOSERS:
            after += 1
        if after == len(text):
            return len(text) if final else None
        if not text[after].isspace():
            continue
        rest = text[after:]
        marks = MARKS.match(rest)
        if marks:
            end = after + marks.end()
            if end == len(text) and not final:
                return None
            return end
        if not final and (not rest.strip() or PARTIAL_MARK.match(rest)):
            return None
        return after
    return None


class SentenceBuffer:
    def __init__(self) -> None:
        self._text = ""

    def feed(self, piece: str) -> list[str]:
        """The sentences that are complete now."""
        self._text += piece
        return self._take(final=False)

    def flush(self) -> list[str]:
        """Whatever is left, once the stream has ended."""
        return self._take(final=True)

    @property
    def pending(self) -> str:
        return self._text

    def _take(self, final: bool) -> list[str]:
        found = []
        while True:
            end = _boundary(self._text, final)
            if end is None and len(self._text) > MAX_SENTENCE:
                cut = self._text.rfind(" ", 0, MAX_SENTENCE)
                end = cut if cut > 0 else MAX_SENTENCE
            if end is None:
                if final and self._text.strip():
                    found.append(self._text.strip())
                    self._text = ""
                return found
            sentence, self._text = self._text[:end].strip(), self._text[end:].lstrip()
            if sentence:
                found.append(sentence)


def split(text: str) -> list[str]:
    """A whole text at once."""
    buffer = SentenceBuffer()
    return buffer.feed(text) + buffer.flush()
