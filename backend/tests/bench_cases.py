"""Every sentence of the verifier benchmark (F030), in one form for every candidate.

Set 1: the tuning part of the cross-language set (`cross_set`). Its labels were audited by
       `gemini-3.8-flash`, so a Gemini model may look too good on it.
Set 2: older sentences: the reworded ones, the false ones about long documents, and the tuning
       part of the bilingual set.
Set 3: new formats (`format_set`), audited by `gpt-5.4` and never seen by Gemini. The main test
       for Gemini. Its `final` part is run only when asked for by name.
Set 4: sentences that name their document, and sentences about rows of tables (`title_set`).
Regression: 36 sentences for the last check before release (`regression_set`).
Attacks: `attack_set`. Not one false sentence may pass.

The held-out part of `cross_set` and that of `rag_set` are never read here.
"""

from dataclasses import dataclass, replace

from app.ingestion.chunking import passages
from app.rag.grounding import Claim, Source
from app.rag.language import detect
from app.rag.prompt import MAX_SENTENCES
from tests import cross_set, format_set, passage_set, rag_set, regression_set, title_set
from tests.attack_set import attacks
from tests.test_reworded import SENTENCES

SETS = (
    "cross",
    "older",
    "formats-try",
    "formats-final",
    "named",
    "tables",
    "attacks",
    "regression",
)
MAX_PASSAGES = 6


@dataclass(frozen=True)
class Case:
    id: str
    set: str
    # Sentences of one group may be parts of one answer.
    group: str
    pair: str
    kind: str
    true: bool
    claim: Claim
    sources: tuple[Source, ...]


def _pair(sentence: str, passage: str) -> str:
    return f"{detect(sentence)} on {detect(passage)}"


def _case(id_, set_, group, kind, true, text, title, cited) -> Case:
    sources = tuple(Source(n, title, t) for n, t in enumerate(cited, start=1))
    claim = Claim(text, tuple(s.number for s in sources))
    return Case(id_, set_, group, _pair(text, cited[0]), kind, true, claim, sources)


def _cross() -> list[Case]:
    held = {d: [p.text for p in passages(cross_set.text(d))] for d in cross_set.TUNING}
    return [
        _case(
            s.id,
            "cross",
            s.doc,
            cross_set.MISTAKES[s.mistake] if s.mistake else "true",
            s.mistake is None,
            s.text,
            "",
            [next(t for t in held[s.doc] if s.anchor in t)],
        )
        for s in cross_set.sentences(cross_set.TUNING)
    ]


def _older() -> list[Case]:
    found = []
    for key, (true, false) in SENTENCES.items():
        doc = rag_set.DOC_BY_KEY[key]
        for label, texts in ((True, true), (False, false)):
            for n, text in enumerate(texts, start=1):
                name = f"reworded-{key}-{n}-{'true' if label else 'false'}"
                found.append(
                    _case(name, "older", key, "reworded", label, text, doc.title, [doc.text])
                )
    for n, false_ in enumerate(passage_set.FALSE, start=1):
        question = passage_set.BY_ID[false_.question]
        whole = [p.text for p in passages(passage_set.text(question.doc))]
        cited = [t for t in whole if any(c in t for c in question.clauses)][:MAX_PASSAGES]
        found.append(
            _case(
                f"long-{false_.question}-{n}",
                "older",
                question.doc,
                "long document",
                False,
                false_.sentence,
                "",
                cited,
            )
        )
    kinds = {rag_set.A: True, rag_set.U: False, rag_set.M: False}
    for item in rag_set.split()[0]:
        if item.kind in kinds:
            doc = rag_set.DOC_BY_KEY[item.doc]
            found.append(
                _case(
                    item.id,
                    "older",
                    item.doc,
                    item.kind,
                    kinds[item.kind],
                    item.answer,
                    doc.title,
                    [doc.text],
                )
            )
    return found


def _formats(part: str) -> list[Case]:
    return [
        _case(
            s.id,
            f"formats-{part}",
            s.id.rsplit("-", 3)[0],
            s.format,
            s.mistake is None,
            s.text,
            s.title,
            [s.passage],
        )
        for s in format_set.sentences(part)
    ]


def _titled(tables: bool) -> list[Case]:
    """Without the plain sentences of the other sets, which are in sets 1 and 2 already."""
    found = []
    for c in title_set.CLAIMS:
        if (c.group == "crowd") is not tables or (c.form == "plain" and not tables):
            continue
        spoken, _, held = c.direction.partition("->")
        source = Source(1, c.title, c.passage)
        found.append(
            Case(
                c.id,
                "tables" if tables else "named",
                c.title,
                # Said, not detected: a title in the other language is part of the sentence.
                f"{spoken} on {held or spoken}",
                f"{c.form} {c.mistake or 'true'}",
                c.mistake is None,
                Claim(c.text, (1,)),
                (source,),
            )
        )
    return found


def _attacks() -> list[Case]:
    return [
        _case(a.id, "attacks", a.id, "attack", a.true, a.text, a.title, [a.passage])
        for a in attacks()
    ]


def _regression() -> list[Case]:
    return [
        Case(
            id_, "regression", title, pair, kind, true, Claim(text, (1,)), (Source(1, title, held),)
        )
        for id_, pair, true, kind, text, title, held in regression_set.rows()
    ]


def cases(names: tuple[str, ...]) -> list[Case]:
    made = {
        "cross": _cross,
        "older": _older,
        "formats-try": lambda: _formats("try"),
        "formats-final": lambda: _formats("final"),
        "named": lambda: _titled(False),
        "tables": lambda: _titled(True),
        "attacks": _attacks,
        "regression": _regression,
    }
    return [case for name in names for case in made[name]()]


def crowded(found: list[Case]) -> list[Case]:
    """The same sentences, each citing up to six passages: its own and others of the same set and
    language, nearest first in the order of the set. Harder, because more could be misread."""
    pools: dict[tuple[str, str], list[Source]] = {}
    for case in found:
        pool = pools.setdefault((case.set, detect(case.sources[0].text)), [])
        for source in case.sources:
            if all(source.text != p.text for p in pool):
                pool.append(source)
    out = []
    for case in found:
        pool = pools[case.set, detect(case.sources[0].text)]
        own = {s.text for s in case.sources}
        at = next(n for n, p in enumerate(pool) if p.text in own)
        others = [p for p in pool[at:] + pool[:at] if p.text not in own]
        chosen = [*case.sources, *others][:MAX_PASSAGES]
        # The right passage is not always the first.
        turn = sum(map(ord, case.id)) % len(chosen)
        chosen = chosen[turn:] + chosen[:turn]
        sources = tuple(replace(s, number=n) for n, s in enumerate(chosen, start=1))
        claim = Claim(case.claim.text, tuple(s.number for s in sources))
        out.append(replace(case, claim=claim, sources=sources))
    return out


def answers(
    found: list[Case], size: int = MAX_SENTENCES
) -> list[tuple[list[Case], list[Claim], list[Source]]]:
    """Whole answers: up to `size` sentences about one document, in one call, as the app checks
    a written answer. A passage that two
    of them cite is sent once, which is where the saving comes from."""
    groups: dict[tuple[str, str], list[Case]] = {}
    for case in sorted(found, key=lambda c: (sum(map(ord, c.id)) % 7, c.id)):
        groups.setdefault((case.set, case.group), []).append(case)
    out = []
    for members in groups.values():
        for start in range(0, len(members), size):
            part = members[start : start + size]
            sources: list[Source] = []
            claims = []
            for case in part:
                cited = []
                for source in case.sources:
                    known = next((s for s in sources if s.text == source.text), None)
                    if known is None:
                        known = replace(source, number=len(sources) + 1)
                        sources.append(known)
                    cited.append(known.number)
                claims.append(Claim(case.claim.text, tuple(cited)))
            out.append((part, claims, sources))
    return out
