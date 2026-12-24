"""Set 3 of the verifier benchmark (F030): invented passages in formats no other test uses.

Seven formats in both languages: a table, contract clauses, questions and answers, a numbered
procedure, a form, a damaged scan, and text that mixes the two scripts. Each fact gives one false
and one true sentence, in English and in Arabic, so every pair of languages meets the same facts.

`try` may be used to improve the instruction to the model; `final` is measured once a model is
chosen from the rest. Gemini has not seen or judged any of it, so it is the main test for Gemini.
The mistakes are those of `cross_set`.
"""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

FOLDER = Path(__file__).parent / "format_docs"
PARTS = ("try", "final")
FORMATS = ("table", "contract", "faq", "procedure", "form", "scan", "mixed")


@dataclass(frozen=True)
class FormatSentence:
    id: str
    format: str
    # "ar on en": an Arabic sentence about an English passage.
    pair: str
    mistake: str | None
    title: str
    passage: str
    anchor: str
    text: str


def sentences(part: str) -> list[FormatSentence]:
    found = []
    for doc in json.loads((FOLDER / f"{part}.json").read_text(encoding="utf-8")):
        for number, fact in enumerate(doc["facts"], start=1):
            for language in ("en", "ar"):
                for label in ("false", "true"):
                    found.append(
                        FormatSentence(
                            f"{doc['id']}-{number}-{language}-{label}",
                            doc["format"],
                            f"{language} on {doc['language']}",
                            fact["mistake"] if label == "false" else None,
                            doc["title"],
                            doc["text"],
                            fact["anchor"],
                            fact[language][label],
                        )
                    )
    return found


def fingerprint(part: str) -> str:
    text = (FOLDER / f"{part}.json").read_text(encoding="utf-8")
    return hashlib.sha256(text.encode()).hexdigest()
