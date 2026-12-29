"""The evidence check: is any found passage close enough to the question to answer from?

A passage counts when its similarity to the question reaches `min_dense`, or reaches the lower
`min_dense_with_words` while it also holds at least `min_coverage` of the question's content
words. Words help within one language; across languages only the similarity can, which is why
the thresholds are tuned per language direction on the bilingual test set. With no passage
counting, the question is refused before any model is asked.

Two of the places are kept for documents in the other language, when they hold evidence. Without
that, passages in the question's own language that only look alike take every place (D120).

When the question was also searched in the other language (app.rag.translate), what that search
found is judged by the translated question and comes first in the places of the other language.
"""

from dataclasses import dataclass

from app.adapters.embedding_models import GroundingThresholds
from app.adapters.vector_store import Hit
from app.ingestion.keywords import variants, words
from app.rag.injection import speaks_to_the_assistant
from app.rag.language import detect

# The passages a model may be given and cite, at most.
MAX_PASSAGES = 6
# The same for a question that needs a whole document which is too long to give (app.rag.router).
MAX_WIDE = 18
# The passages of a search that compete for them. Later ones are there for `KEPT` only.
SEARCH_LIMIT = 12
# The places kept for the other language.
KEPT = 2
# Question words that carry no topic, in the form `normalize` leaves them.
QUESTION_WORDS = set(
    (
        "what which who whom whose when where why how is are was were be been do does did can "
        "could would should will shall may might must the a an of to in on at for from by with "
        "about into and or not no this that these those there here it its they them their our "
        "your you me my we us i tell please give list show explain much many any some all "
        "have has had get got if than then so also"
    ).split()
    + (
        "ما ماذا من متى اين كيف كم هل لماذا لما اي هي هو هم هن انا نحن انت انتم في على عن الى "
        "حتى مع او ام و ثم لكن ان اذا التي الذي الذين هذا هذه ذلك تلك هناك هنا ايضا كان كانت "
        "يكون تكون لدى عند كل بعض اخبرني اريد ممكن يمكن رجاء"
    ).split()
)


@dataclass(frozen=True)
class Evidence:
    hit: Hit
    coverage: float


def content_words(text: str) -> list[str]:
    return [w for w in dict.fromkeys(words(text)) if w not in QUESTION_WORDS and len(w) > 1]


def coverage(question_words: list[str], passage: str) -> float:
    """The share of the question's content words found in the passage, in any of their forms."""
    if not question_words:
        return 0.0
    found = {v for w in words(passage) for v in variants(w)}
    matched = sum(1 for w in question_words if any(v in found for v in variants(w)))
    return matched / len(question_words)


def _counting(hits: list[Hit], question: str, limits: GroundingThresholds) -> dict[int, Evidence]:
    asked = content_words(question)
    passing: dict[int, Evidence] = {}
    for n, hit in enumerate(hits):
        if speaks_to_the_assistant(hit.chunk.text):
            continue
        share = coverage(asked, hit.chunk.text)
        strong = hit.dense >= limits.min_dense or (
            hit.dense >= limits.min_dense_with_words and share >= limits.min_coverage
        )
        if strong:
            passing[n] = Evidence(hit, share)
    return passing


def select(
    hits: list[Hit],
    question: str,
    limits: GroundingThresholds,
    kept: int = KEPT,
    translated: tuple[list[Hit], str] | None = None,
    most: int = MAX_PASSAGES,
) -> list[Evidence]:
    """The passages that count as evidence, best first. Empty means refuse. A passage that
    tries to instruct the assistant never counts (app.rag.injection). `translated`: what the
    question found in the other language's documents, and its translation. `most`: how many
    passages to give."""
    passing = _counting(hits, question, limits)
    language = detect(question)
    other = [detect(hit.chunk.text) != language for hit in hits]
    chosen = [passing[n] for n in pick(list(passing), other, [h.dense for h in hits], kept, most)]
    found = list(_counting(*translated, limits).values()) if translated else []
    if not found:
        return chosen
    own = [e for e in chosen if detect(e.hit.chunk.text) == language]
    ids = {e.hit.chunk.id for e in found}
    found += [e for e in chosen if e not in own and e.hit.chunk.id not in ids]
    found = found[: max(kept, most - len(own))]
    return own[: most - len(found)] + found


def pick(
    passing: list[int],
    other: list[bool],
    dense: list[float],
    kept: int = KEPT,
    most: int = MAX_PASSAGES,
) -> list[int]:
    """Which of the hits that count are given, by their place in the search result."""
    chosen = [n for n in passing if n < max(SEARCH_LIMIT, most)][:most]
    nearest = sorted((n for n in passing if other[n]), key=lambda n: (-dense[n], n))[:kept]
    have = sum(other[n] for n in chosen)
    for n in [n for n in nearest if n not in chosen][: max(kept - have, 0)]:
        if len(chosen) == most:
            chosen.remove([m for m in chosen if not other[m]][-1])
        chosen.append(n)
    return chosen
