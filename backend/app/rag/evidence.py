"""The evidence check: is any found passage close enough to the question to answer from?

A passage counts when its similarity to the question reaches `min_dense`, or reaches the lower
`min_dense_with_words` while it also holds at least `min_coverage` of the question's content
words. Words help within one language; across languages only the similarity can, which is why
the thresholds are tuned per language direction on the bilingual test set. With no passage
counting, the question is refused before any model is asked.
"""

from dataclasses import dataclass

from app.adapters.embedding_models import GroundingThresholds
from app.adapters.vector_store import Hit
from app.ingestion.keywords import variants, words
from app.rag.injection import speaks_to_the_assistant

# The passages a model may be given and cite, at most.
MAX_PASSAGES = 6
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


def select(hits: list[Hit], question: str, limits: GroundingThresholds) -> list[Evidence]:
    """The passages that count as evidence, best first. Empty means refuse. A passage that
    tries to instruct the assistant never counts (app.rag.injection)."""
    asked = content_words(question)
    chosen = []
    for hit in hits:
        if speaks_to_the_assistant(hit.chunk.text):
            continue
        share = coverage(asked, hit.chunk.text)
        strong = hit.dense >= limits.min_dense or (
            hit.dense >= limits.min_dense_with_words and share >= limits.min_coverage
        )
        if strong:
            chosen.append(Evidence(hit, share))
        if len(chosen) == MAX_PASSAGES:
            break
    return chosen
