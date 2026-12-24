"""True and false sentences in one language about invented documents in the other (F030).

`cross_docs/NAME.txt` is a document and `cross_docs/NAME.rows` its sentences, one fact a line:

    mistake|words of the document that hold the fact|false sentence|true sentence, or -

Each fact gives at most one false and one true sentence, so the sentences are close to independent.
The mistakes are: C a dropped condition, R a reversed rule, N a wrong number or date, P a wrong
person or approver, A an added claim, X "always" or "never" where the document has an exception.

The held-out documents decide whether a fix is good enough. They were written before any run, are
measured once, and are never used to choose a value. FINGERPRINT fails the tests if they change.
"""

import hashlib
from dataclasses import dataclass
from pathlib import Path

FOLDER = Path(__file__).parent / "cross_docs"
MISTAKES = {
    "C": "dropped condition",
    "R": "reversed rule",
    "N": "wrong number or date",
    "P": "wrong person or approver",
    "A": "added claim",
    "X": "always or never",
}
# Name: the language of the document. The sentences are in the other one.
TUNING = {"tuning_en": "en", "tuning_ar": "ar"}
HELD_OUT = {"held_en_1": "en", "held_en_2": "en", "held_ar_1": "ar", "held_ar_2": "ar"}
FINGERPRINT = "bc173343386731efc869748a3079504f9b0aefd883bbdaeeb0fede413ca56c51"


@dataclass(frozen=True)
class Sentence:
    id: str
    doc: str
    # "ar on en": an Arabic sentence about an English document.
    direction: str
    # A key of MISTAKES for a false sentence, None for a true one.
    mistake: str | None
    # Words of the document that hold the fact.
    anchor: str
    text: str


def text(doc: str) -> str:
    return (FOLDER / f"{doc}.txt").read_text(encoding="utf-8")


def sentences(docs: dict[str, str]) -> list[Sentence]:
    found = []
    for doc, language in docs.items():
        direction = "ar on en" if language == "en" else "en on ar"
        rows = (FOLDER / f"{doc}.rows").read_text(encoding="utf-8").splitlines()
        for number, row in enumerate(rows, start=1):
            mistake, anchor, false, true = row.split("|")
            key = f"{doc}-{number}"
            found.append(Sentence(f"{key}-false", doc, direction, mistake, anchor, false))
            if true != "-":
                found.append(Sentence(f"{key}-true", doc, direction, None, anchor, true))
    return found


def fingerprint() -> str:
    """Of the held-out files. Read as text, so Windows line ends do not change it."""
    digest = hashlib.sha256()
    for doc in HELD_OUT:
        for ending in ("txt", "rows"):
            digest.update((FOLDER / f"{doc}.{ending}").read_text(encoding="utf-8").encode())
    return digest.hexdigest()
