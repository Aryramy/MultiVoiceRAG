"""Compares ways to find the row of a table among many documents that look alike. Changes nothing
in the app: search is repeated here in memory, from the app's own parts, so that a way can be
measured before it is built. `today` is the app before D120, and `BUILT` is what it does since
(test_bench_search compares the two).

    python -m tests.bench_search --out search-options.json

The parts of a way:
- `lines`: the keyword half looks at each table row by itself, below the title of its document,
  and question words ("how long does") are no keywords. A passage counts as its best row.
- `titled`: the search model reads the document's title above each passage.
- `reserve`: so many of the six places are kept for the other language, if it has evidence.
- `rows`: table passages of at most this many rows. 0: as the app cuts them.
- `row_vectors`: the search model also reads each table row by itself, below the title. A passage
  counts as its best row.

Marks, set before the first run, for the way to be built:
- the right row is given for 0.90 of the questions within a language and 0.80 across languages,
  for each kind of question in both crowds. Across languages with the name of the document
  ("named", fleet_set) is reported only: it also needs the name itself to be translated.
- no question of the earlier sets that works today is lost.
- at most 10% more text is given to the model.
Of the ways that pass, the simplest is taken: the first in WAYS.

Not measured here: the sentence check, refusals and hidden documents. `rag-eval` measures those
on the app itself, once a way is built.
"""

import argparse
import asyncio
import json
import math
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from app.adapters.embeddings import build_embedder
from app.adapters.vector_store import EXTRA_RESULTS, fuse
from app.core.config import Settings
from app.ingestion.chunking import passages
from app.ingestion.inspect_file import MAX_PAGES
from app.ingestion.keywords import passage_terms, query_terms, words
from app.ingestion.parse_file import extract
from app.rag import evidence
from app.rag.language import detect
from app.rag.search import SEARCH_LIMIT
from tests import fleet_set, passage_set, rag_set, table_crowd, table_set, test_id_lookup
from tests.test_table_search import MARKS, crowd_questions, holds
from tests.test_table_search import questions as lantern_questions

MORE_TEXT = 1.10
# What the prompt adds around each passage (app.rag.prompt).
WRAPPER_CHARS = 90
REPORT_ONLY = {"named ar->en", "named en->ar"}


@dataclass(frozen=True)
class Way:
    lines: bool = False
    titled: bool = False
    reserve: int = 0
    rows: int = 0
    row_vectors: bool = False


WAYS = {
    "today": Way(),
    "A lines": Way(lines=True),
    "B lines, titled": Way(lines=True, titled=True),
    "C lines, reserve 2": Way(lines=True, reserve=2),
    "BC lines, titled, reserve 2": Way(lines=True, titled=True, reserve=2),
    "D lines, reserve 2, 3 rows": Way(lines=True, reserve=2, rows=3),
    "BD lines, titled, reserve 2, 3 rows": Way(lines=True, titled=True, reserve=2, rows=3),
    "R lines, row vectors": Way(lines=True, row_vectors=True),
    "RC lines, row vectors, reserve 2": Way(lines=True, row_vectors=True, reserve=2),
}

BUILT = "RC lines, row vectors, reserve 2"


@dataclass(frozen=True)
class Doc:
    key: str
    title: str
    content: bytes
    kind: str


@dataclass(frozen=True)
class Asked:
    group: str
    text: str
    # Whether a given passage is the right one, or None where `clauses` count.
    doc: str
    row: tuple[str, ...] = ()
    clauses: tuple[str, ...] = ()


@dataclass(frozen=True)
class Passage:
    doc: str
    title: str
    text: str
    language: str


def table_rows(text: str) -> list[str]:
    return [line for line in text.split("\n") if line.startswith("|")]


def smaller(text: str, size: int) -> list[str]:
    """A table passage in parts of `size` rows, each with the title above them."""
    rows = table_rows(text)
    if not size or len(rows) <= size:
        return [text]
    lines = text.split("\n")
    first = next(n for n, line in enumerate(lines) if line.startswith("|"))
    # Text and table together: left whole.
    if any(not line.startswith("|") for line in lines[first:]):
        return [text]
    return ["\n".join([*lines[:first], *rows[n : n + size]]) for n in range(0, len(rows), size)]


def units(passage: Passage) -> list[str]:
    """What is matched by itself: each row, or the whole text without a table."""
    return [f"{passage.title}\n{x}" for x in table_rows(passage.text) or [passage.text]]


def read(docs: list[Doc]) -> list[Passage]:
    found = []
    with tempfile.TemporaryDirectory() as folder:
        for doc in docs:
            path = Path(folder) / f"file.{doc.kind}"
            path.write_bytes(doc.content)
            _, items = extract(path, doc.kind, 1, MAX_PAGES)
            for item in items:
                found += [
                    Passage(doc.key, doc.title, p.text, detect(p.text))
                    for p in passages(item["text"])
                ]
    return found


class Vectors:
    """Every text is given to the search model once."""

    def __init__(self, embedder) -> None:
        self.embedder, self.known = embedder, {}

    async def of(self, texts: list[str], questions: bool = False) -> list[list[float]]:
        new = [t for t in dict.fromkeys(texts) if (questions, t) not in self.known]
        embed = self.embedder.embed_queries if questions else self.embedder.embed
        for text, vector in zip(new, await embed(new), strict=True):
            self.known[questions, text] = vector
        return [self.known[questions, t] for t in texts]


class Keywords:
    """Qdrant's keyword score: the saved weights times the rarity of each word."""

    def __init__(self, texts: list[tuple[int, str]]) -> None:
        self.found = [(owner, passage_terms(text)) for owner, text in texts]
        self.count = Counter(term for _, terms in self.found for term in terms)

    def scores(self, question: str) -> dict[int, float]:
        total = len(self.found)
        weights = {
            term: math.log((total - self.count[term] + 0.5) / (self.count[term] + 0.5) + 1)
            for term in query_terms(question)
        }
        best: dict[int, float] = {}
        for owner, terms in self.found:
            score = sum(terms[t] * w for t, w in weights.items() if t in terms)
            if score > 0:
                best[owner] = max(best.get(owner, 0.0), score)
        return best


def top(scores: dict[int, float], count: int) -> list[int]:
    return sorted(scores, key=lambda k: (-scores[k], k))[:count]


def dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


class Index:
    """The passages of one workspace, as one way stores them."""

    def __init__(self, way: Way, limits) -> None:
        self.way, self.limits = way, limits

    async def fill(self, found: list[Passage], vectors: Vectors) -> None:
        self.passages = [
            Passage(p.doc, p.title, text, p.language)
            for p in found
            for text in smaller(p.text, self.way.rows)
        ]
        by_line = [(n, u) for n, p in enumerate(self.passages) for u in units(p)]
        whole = [(n, p.text) for n, p in enumerate(self.passages)]
        self.keywords = Keywords(by_line if self.way.lines else whole)
        read_by_model = [
            (n, f"{p.title}\n{p.text}" if self.way.titled else p.text)
            for n, p in enumerate(self.passages)
        ]
        if self.way.row_vectors:
            read_by_model += [(n, u) for n, u in by_line if table_rows(u)]
        owners = [n for n, _ in read_by_model]
        self.vectors = list(
            zip(owners, await vectors.of([t for _, t in read_by_model]), strict=True)
        )

    def given(self, question: str, vector: list[float]) -> list[int]:
        """The passages the model would get, as `VectorStore.search` and `evidence.select`."""
        cosines: dict[int, float] = {}
        for n, stored in self.vectors:
            cosines[n] = max(cosines.get(n, -1.0), dot(vector, stored))
        kept = [w for w in words(question) if w not in evidence.QUESTION_WORDS]
        scores = self.keywords.scores(" ".join(kept) if self.way.lines else question)
        size = SEARCH_LIMIT * EXTRA_RESULTS
        candidates = {*top(cosines, size), *top(scores, size)}
        # The best of the other language, which the first two lists may leave out.
        language = detect(question)
        others = {n: c for n, c in cosines.items() if self.passages[n].language != language}
        fused = fuse(
            {n: cosines[n] for n in candidates},
            {n: s for n, s in scores.items() if n in candidates and s >= self._least(scores, size)},
        )
        chosen = self._evidence(top(fused, SEARCH_LIMIT), cosines, question)
        if not self.way.reserve:
            return chosen
        wanted = self._evidence(top(others, SEARCH_LIMIT), cosines, question)[: self.way.reserve]
        missing = [n for n in wanted if n not in chosen]
        have = sum(self.passages[n].language != language for n in chosen)
        for n in missing[: max(self.way.reserve - have, 0)]:
            if len(chosen) == evidence.MAX_PASSAGES:
                same = [m for m in chosen if self.passages[m].language == language]
                chosen.remove(same[-1])
            chosen.append(n)
        return chosen

    @staticmethod
    def _least(scores: dict[int, float], size: int) -> float:
        """The keyword list ends here; a passage below it has no keyword score in the app."""
        kept = top(scores, size)
        return scores[kept[-1]] if kept else 0.0

    def _evidence(self, order: list[int], cosines: dict[int, float], question: str) -> list[int]:
        hits = [
            SimpleNamespace(
                n=n, dense=cosines[n], chunk=SimpleNamespace(text=self.passages[n].text)
            )
            for n in order
        ]
        return [e.hit.n for e in evidence.select(hits, question, self.limits, kept=0)]


def workspaces() -> dict[str, tuple[list[Doc], list[Asked]]]:
    lantern = Doc("lantern", "Lantern Library agreement", table_set.PDF.read_bytes(), "pdf")
    alone = [Asked(f"lantern {d}", q, "lantern", row) for d, q, row in lantern_questions()]
    crowd = [Doc(a.title, a.title, a.docx(), "docx") for a in table_crowd.AGREEMENTS]
    crowd_asked = [
        Asked(f"{kind} {d}", q, a.title, row)
        for a in table_crowd.AGREEMENTS
        for kind, (d, q, row) in crowd_questions(a)
    ]
    fleet = [Doc(p.title, p.title, p.docx(), "docx") for p in fleet_set.PLANS]
    fleet_asked = [
        Asked(f"{kind} {d}", q, p.title, row)
        for p in fleet_set.PLANS
        for kind, d, q, row in fleet_set.questions(p)
    ]
    # A text file is given its name as title.
    prose = [Doc(d.key, d.title, d.text.encode(), "txt") for d in rag_set.DOCS]
    prose += [
        Doc(key, name, passage_set.text(key).encode(), kind)
        for key, (name, kind, _) in passage_set.DOCS.items()
    ]
    prose_asked = [
        Asked("clauses", q.text, q.doc, clauses=q.clauses) for q in passage_set.QUESTIONS
    ]
    prose_asked += [
        Asked("bilingual set", i.question, i.doc) for i in rag_set.ITEMS if i.kind == "answerable"
    ]
    orders = [
        Doc(f"{language}-{n}", f"WO {language}", text.format(n=n).encode(), "txt")
        for language, text in test_id_lookup.PASSAGE.items()
        for n in test_id_lookup.NUMBERS
    ]
    order_asked = [
        Asked("order numbers", q.format(n=n), f"{language}-{n}")
        for language, q in test_id_lookup.QUESTION.items()
        for n in test_id_lookup.NUMBERS
    ]
    return {
        "crowd": ([lantern, *crowd], alone + crowd_asked),
        "fleet": (fleet, fleet_asked),
        "prose": (prose, prose_asked),
        "orders": (orders, order_asked),
    }


def answered(asked: Asked, given: list[Passage]) -> bool:
    if asked.clauses:
        return all(any(c in p.text for p in given) for c in asked.clauses)
    return any(p.doc == asked.doc and (not asked.row or holds(p.text, asked.row)) for p in given)


def judge(ways: dict[str, dict]) -> None:
    today = ways["today"]
    for result in ways.values():
        short = {
            name: f"{c['given']} of {c['n']}"
            for name, c in result["groups"].items()
            if name.startswith(("crowd own", "crowd named", "fleet own", "fleet named"))
            and name.split(" ", 1)[1] not in REPORT_ONLY
            and c["given"] / c["n"] < MARKS[name.split()[2]]
        }
        earlier = ("crowd lantern", "prose", "orders")
        lost = [
            f"{name}: {q}"
            for name, c in result["groups"].items()
            if name.startswith(earlier)
            for q in c["missed"]
            if q not in today["groups"][name]["missed"]
        ]
        more = {
            name: round(chars / today["chars"][name], 2) for name, chars in result["chars"].items()
        }
        result["below_mark"], result["lost"], result["text"] = short, lost, more
        result["passes"] = not short and not lost and max(more.values()) <= MORE_TEXT


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=Path("search-options.json"))
    out = parser.parse_args().out
    embedder = build_embedder(Settings(_env_file=None))
    vectors = Vectors(embedder)
    ways: dict[str, dict] = {name: {"groups": {}, "chars": {}} for name in WAYS}
    for space, (docs, asked) in workspaces().items():
        found = read(docs)
        asked_vectors = await vectors.of([a.text for a in asked], questions=True)
        for name, way in WAYS.items():
            index = Index(way, embedder.thresholds)
            await index.fill(found, vectors)
            chars = 0
            for a, vector in zip(asked, asked_vectors, strict=True):
                given = [index.passages[n] for n in index.given(a.text, vector)]
                chars += sum(len(p.text) + WRAPPER_CHARS for p in given)
                group = ways[name]["groups"].setdefault(
                    f"{space} {a.group}", {"n": 0, "given": 0, "missed": []}
                )
                group["n"] += 1
                if answered(a, given):
                    group["given"] += 1
                else:
                    group["missed"].append(a.text)
            ways[name]["chars"][space] = max(round(chars / len(asked)), 1)
            print(f"{space}: {name}, {len(index.passages)} passages", flush=True)
    judge(ways)
    report = {"model": embedder.model, "ways": ways}
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(table(ways))


def table(ways: dict[str, dict]) -> str:
    names = list(ways)
    lines = ["| | " + " | ".join(names) + " |", "|---" * (len(names) + 1) + "|"]
    for group, counts in ways["today"]["groups"].items():
        cells = [str(ways[n]["groups"][group]["given"]) for n in names]
        lines.append(f"| {group} (of {counts['n']}) | " + " | ".join(cells) + " |")
    for space in ways["today"]["chars"]:
        lines.append(
            f"| text, {space} | " + " | ".join(str(ways[n]["text"][space]) for n in names) + " |"
        )
    lines.append("| lost | " + " | ".join(str(len(ways[n]["lost"])) for n in names) + " |")
    lines.append(
        "| passes | " + " | ".join("yes" if ways[n]["passes"] else "no" for n in names) + " |"
    )
    return "\n".join(lines)


if __name__ == "__main__":
    asyncio.run(main())
