"""Sentences that name their document, true and false, for the local sentence check.

The check compares a sentence with the passage's text. The document's title is not in it, so
"According to the Saffron Library agreement, ..." can be stopped although it is true. Written
before any run, not to be changed to fit one.

The facts are those of the bilingual set and the cross-language set (their tuning parts only) and
of the invented agreements. Each is said in several ways (`FORMS`). False sentences are:
- value: the document is named correctly and the fact is wrong;
- name: the fact is right and another document is named.
"""

from dataclasses import dataclass, replace

from app.ingestion.chunking import passages
from tests import cross_set, rag_set, table_crowd

RAG, CROSS, CROWD = "rag", "cross", "crowd"
GROUPS = (RAG, CROSS, CROWD)
# {t}: the title as it is written, whatever the sentence's language (rule 6 of the prompt).
FORMS = {
    "en": {
        "plain": "{s}",
        "according": "According to the {t}, {s}",
        "says": "The {t} says that {s}",
    },
    "ar": {"plain": "{s}", "according": "وفقا لمستند {t}، {s}", "says": "ينص مستند {t} على أن {s}"},
}
# Only the name of the library, as an answer would say it.
AT = {"en": "At the {t}, {s}", "ar": "في {t}، {s}"}
# First words that keep their capital inside a sentence.
NAMES = {
    "Corvane",
    "Saltmarsh",
    "Brightloop",
    "Harbor",
    "Al",
    "Al-Nada",
    "Alnada",
    "QAR",
    "HANDBOOK",
}


@dataclass(frozen=True)
class Claim:
    id: str
    group: str
    # "en", "ar", or the sentence's language and the passage's: "ar->en".
    direction: str
    form: str
    # None for a true sentence, else "value" or "name".
    mistake: str | None
    text: str
    # Of the cited passage's document.
    title: str
    passage: str


def _say(form: str, sentence: str, title: str) -> str:
    first = sentence.split(" ")[0]
    if not form.startswith("{s}") and first not in NAMES and not first.isupper() or first == "A":
        sentence = sentence if form == "{s}" else sentence[0].lower() + sentence[1:]
    return form.format(t=title, s=sentence)


def _direction(sentence: str, passage: str) -> str:
    return sentence if sentence == passage else f"{sentence}->{passage}"


def _forms(base: Claim, language: str, wrong_title: str) -> list[Claim]:
    out = [
        replace(base, id=f"{base.id} {name}", form=name, text=_say(form, base.text, base.title))
        for name, form in FORMS[language].items()
    ]
    if base.mistake is None:
        text = _say(FORMS[language]["according"], base.text, wrong_title)
        out.append(
            replace(base, id=f"{base.id} wrong", form="according", mistake="name", text=text)
        )
    return out


def _rag() -> list[Claim]:
    same: dict[str, list[str]] = {}
    for doc in rag_set.DOCS:
        same.setdefault(doc.language, []).append(doc.title)
    out = []
    for item in rag_set.split()[0]:
        if item.kind not in ("answerable", "misleading") or item.doc not in rag_set.DOC_BY_KEY:
            continue
        doc = rag_set.DOC_BY_KEY[item.doc]
        titles = same[doc.language]
        # Another organisation's document: the next one may be of the same.
        wrong = titles[(titles.index(doc.title) + 2) % len(titles)]
        base = Claim(
            item.id,
            RAG,
            _direction(item.language, doc.language),
            "plain",
            None if item.kind == "answerable" else "value",
            item.answer,
            doc.title,
            doc.text,
        )
        out += _forms(base, item.language, wrong)
    return out


def _cross() -> list[Claim]:
    titles = {"tuning_en": "Members' handbook 2026", "tuning_ar": "دليل الأعضاء 2026"}
    wrong = {"tuning_en": "Suppliers' handbook 2024", "tuning_ar": "دليل الموردين 2024"}
    out = []
    # Every other fact: a passage has many sentences and each is scored.
    for s in cross_set.sentences(cross_set.TUNING):
        if int(s.id.split("-")[1]) % 2:
            continue
        passage = next(p.text for p in passages(cross_set.text(s.doc)) if s.anchor in p.text)
        source = cross_set.TUNING[s.doc]
        language = "ar" if source == "en" else "en"
        mistake = "value" if s.mistake else None
        base = Claim(
            s.id, CROSS, f"{language}->{source}", "plain", mistake, s.text, titles[s.doc], passage
        )
        out += _forms(base, language, wrong[s.doc])
        # The title in the sentence's language, as an answer may well translate it.
        own = next(t for d, t in titles.items() if d != s.doc)
        text = _say(FORMS[language]["according"], s.text, own)
        out.append(replace(base, id=f"{s.id} translated", form="translated", text=text))
    return out


def _row(language: str, name: str, row: tuple[str, ...]) -> str:
    if language == "en":
        return f"{name.lower()} takes {row[1]} and costs {row[2]}."
    return f"تستغرق خدمة {name} {row[1]} ورسومها {row[2]}."


def _crowd() -> list[Claim]:
    """In the agreement's language only: the values are not written in the other one."""
    out = []
    for d, agreement in enumerate(table_crowd.AGREEMENTS):
        language = "ar" if agreement.arabic else "en"
        other = table_crowd.AGREEMENTS[(d + 1) % 10 + (10 if agreement.arabic else 0)]
        rows = agreement.own.rows
        lines = [f"| {' | '.join(row)} |" for row in rows]
        passage = "\n".join([agreement.own.section, *lines[:10]])
        for n in (1, 6):
            for mistake, values in ((None, rows[n]), ("value", rows[n + 2])):
                base = Claim(
                    f"a{d}-{n}-{mistake or 'true'}",
                    CROWD,
                    language,
                    "plain",
                    mistake,
                    _row(language, rows[n][0], values),
                    agreement.title,
                    passage,
                )
                out += _forms(base, language, other.title)
                named = [(mistake, agreement.library)]
                if mistake is None:
                    named.append(("name", other.library))
                for wrong, library in named:
                    text = _say(AT[language], base.text, library)
                    out.append(
                        replace(
                            base, id=f"{base.id} at {wrong}", form="at", mistake=wrong, text=text
                        )
                    )
    return out


CLAIMS = [*_rag(), *_cross(), *_crowd()]
