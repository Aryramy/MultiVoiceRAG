"""Which passages a sentence of an answer cites. A sentence without a citation, or with one that is
not among the passages of this request, is never sent. Whether the passages support it is for the
judge (app.rag.grounding).
"""

import re
from collections.abc import Container
from dataclasses import dataclass

MARK = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
WORD = re.compile(r"\w+")


@dataclass(frozen=True)
class Verdict:
    passed: bool
    code: str | None
    cited: tuple[int, ...] = ()


def citations(sentence: str) -> list[int]:
    found = []
    for group in MARK.findall(sentence):
        found += [int(n) for n in re.split(r"\s*,\s*", group)]
    return list(dict.fromkeys(found))


def without_marks(sentence: str) -> str:
    return re.sub(r"\s+([.!?؟۔…,،])", r"\1", MARK.sub("", sentence)).strip()


def only_given(sentence: str, given: Container[int]) -> str:
    """The sentence without the marks of passages that are not among `given`."""

    def keep(mark: re.Match[str]) -> str:
        numbers = [str(n) for n in citations(mark[0]) if n in given]
        return f"[{', '.join(numbers)}]" if numbers else ""

    return MARK.sub(keep, sentence).strip()


def citation_problem(cited: tuple[int, ...], text: str, given: Container[int]) -> str | None:
    """Why this sentence cannot be judged, or None. `text`: the sentence without its marks."""
    if not cited:
        return "no_citation"
    if any(n not in given for n in cited):
        return "unknown_citation"
    return None if WORD.search(text) else "empty_sentence"
