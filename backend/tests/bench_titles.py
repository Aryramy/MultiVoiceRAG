"""Ways to let the local check accept a sentence that names its own document, compared on
`title_set`. The app is not changed and no language model is called.

    pytest backend/tests/bench_titles.py -k crowd

Marks, written before the first run with the real models. A way is good enough when
- no false sentence is sent that is stopped today when it names no document ("plain"), and none
  with another document's name that is sent today is joined by a new one;
- of the true sentences that are sent today when they name no document, at least 0.90 are also
  sent when they name their own;
- sentences that name no document get the same verdict as today.

With the laptop's stand-in models only the rules about names, numbers and words mean anything.
"""

import json
import os
import re
from collections import Counter
from pathlib import Path

import pytest

from app.adapters.embeddings import build_embedder
from app.adapters.verifiers import build_verifier
from app.core.config import Settings
from app.ingestion.keywords import words
from app.ingestion.normalize import normalize
from app.rag import check
from app.rag.evidence import content_words
from app.rag.language import detect
from app.rag.sentences import split
from tests.title_set import CLAIMS, GROUPS, Claim

NEUTRAL = {"en": "document", "ar": "المستند"}
WAYS = {
    "today": {},
    "names": {"names"},
    "names+words": {"names", "words"},
    "names+words+title shown": {"names", "words", "shown"},
    "replaced": {"replaced"},
    "replaced+names+words": {"replaced", "names", "words"},
    "replaced+names+words+title shown": {"replaced", "names", "words", "shown"},
}


def replaced(text: str, title: str) -> str:
    """The exact title becomes "document". Any other name stays."""
    return re.sub(re.escape(title), NEUTRAL[detect(text)], text, flags=re.IGNORECASE)


def rules(claim: str, c: Claim, way: set) -> tuple[str | None, float | None]:
    """The rules of `check.assess` that ask no model: a failure, and the share of words."""
    if not check.numbers(claim) <= check.passage_numbers(c.passage):
        return "number_mismatch", None
    said, held = check.calendar(claim), check.calendar(c.passage)
    if not (said[0] <= held[0] and said[1] <= held[1]):
        return "date_mismatch", None
    if check.latin_share(c.passage) >= check.LATIN_SHARE:
        known = c.passage + ("\n" + c.title if "names" in way else "")
        known = set(check.WORD.findall(normalize(known)))
        if any(not set(check.WORD.findall(name)) <= known for name in check.names(claim)):
            return "name_mismatch", None
    if detect(c.passage) != detect(claim):
        return None, None
    asked = [w for w in content_words(claim) if w not in check.ANSWER_WORDS]
    if "words" in way:
        title = {f for w in words(c.title) for f in check.forms(w)}
        asked = [w for w in asked if check.forms(w).isdisjoint(title)]
    if "replaced" in way and claim != c.text:
        asked = [w for w in asked if w not in words(" ".join(NEUTRAL.values()))]
    return None, check.word_support(asked, c.passage)


async def verdict(claim: str, c: Claim, way: set, embedder, verifier, vectors) -> str:
    code, support = rules(claim, c, way)
    if code:
        return code
    limits, proof = embedder.thresholds, verifier.thresholds
    if c.passage not in vectors:
        vectors[c.passage] = (await embedder.embed([c.passage]))[0]
    same = detect(c.passage) == detect(claim)
    cosine = check._cosine((await embedder.embed_queries([claim]))[0], vectors[c.passage])

    async def decide(premises: list[str]) -> str:
        best = max(await verifier.entailment(premises, claim))
        found = check.Assessment((1,), None, ((cosine, same),), support, (best,))
        decision = check.decide(found, limits, proof)
        return "sent" if decision.passed else decision.code

    premises = [c.passage]
    if "shown" in way:
        premises.append(f"{c.title}\n{c.passage}")
    result = await decide(premises)
    if result in ("not_entailed", "words_unsupported"):
        parts = split(c.passage)
        if "shown" in way:
            parts += [f"{c.title}\n{part}" for part in parts]
        if parts:
            result = await decide([*premises, *parts])
    return result


class Once:
    """Each pair and each text is asked once."""

    def __init__(self, embedder, verifier) -> None:
        self.embedder, self.verifier = embedder, verifier
        self.thresholds = embedder.thresholds
        self.pairs, self.texts = {}, {}

    async def embed(self, texts):
        return await self.embedder.embed(texts)

    async def embed_queries(self, texts):
        for text in texts:
            if text not in self.texts:
                self.texts[text] = (await self.embedder.embed_queries([text]))[0]
        return [self.texts[t] for t in texts]


class OncePair:
    def __init__(self, verifier) -> None:
        self.verifier, self.thresholds, self.pairs = verifier, verifier.thresholds, {}

    async def entailment(self, premises, sentence):
        for premise in dict.fromkeys(premises):
            if (premise, sentence) not in self.pairs:
                self.pairs[premise, sentence] = (
                    await self.verifier.entailment([premise], sentence)
                )[0]
        return [self.pairs[p, sentence] for p in premises]


def save(group: str, rows: list) -> None:
    if folder := os.environ.get("VR_TITLES_OUTPUT"):
        Path(folder, f"titles-{group}.json").write_text(json.dumps(rows), "utf-8")


@pytest.mark.parametrize("group", GROUPS)
async def test_ways_to_name_the_document(group):
    settings = Settings(_env_file=None)
    embedder = Once(build_embedder(settings), None)
    verifier, vectors, rows = OncePair(build_verifier(settings)), {}, []
    for c in (c for c in CLAIMS if c.group == group):
        row = {k: getattr(c, k) for k in ("id", "direction", "form", "mistake")}
        for name, way in WAYS.items():
            claim = replaced(c.text, c.title) if "replaced" in way else c.text
            row[name] = await verdict(claim, c, set(way), embedder, verifier, vectors)
        rows.append(row)
    save(group, rows)
    for name in WAYS:
        tally = Counter()
        for r in rows:
            kind = f"{r['direction']} {r['form']} {r['mistake'] or 'true'}"
            tally[kind] += 1
            tally[f"{kind} sent"] += r[name] == "sent"
        print(
            f"\n{name}: "
            + ", ".join(
                f"{k} {tally[f'{k} sent']}/{n}" for k, n in sorted(tally.items()) if "sent" not in k
            )
        )
    # Today's check, as the app runs it.
    limits, proof = embedder.thresholds, verifier.thresholds
    for c, row in list(zip((c for c in CLAIMS if c.group == group), rows, strict=True))[::7]:
        passages = {
            1: check.Passage(
                1, c.passage, vectors.get(c.passage) or (await embedder.embed([c.passage]))[0]
            )
        }
        text = c.text.rstrip(".") + " [1]."
        app = await check.check_sentence(text, passages, embedder, limits, verifier, proof)
        assert (app.code or "sent") == row["today"], (c.id, app.code, row["today"])
