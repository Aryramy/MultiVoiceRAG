"""The sentence check, made before a sentence is sent. No language model is asked.

A sentence passes only if:
1. it cites at least one passage, as [n], and every n is a passage given in this request (all
   of them already filtered to what this user may open);
2. every number in it appears in a cited passage. Arabic-Indic and Western digits are the same,
   and small number words count as their digits ("three", "ثلاثة", 3);
3. every month and weekday it names appears in a cited passage, in either language;
4. every name written in Latin letters appears in a cited passage, when that passage itself is
   written mostly in Latin letters (a name cannot be compared across scripts, so for an Arabic
   passage only the meaning check covers it);
5. when a cited passage is in the sentence's language, enough of the sentence's content words
   appear in it (`min_support`), so a sentence cannot slip in a claim such as "free" that its
   passage never makes. Forms of one word count as the same word ("reconcile",
   "reconciled"). If the entailment model has a value for reworded sentences
   (`min_entailment_reworded`, off by default), a passage in the sentence's language that
   reaches that much higher value makes up for the missing words;
6. one cited passage is both close enough in meaning (the cosine of the two vectors reaches the
   floor) and entails it (an entailment model's probability reaches its threshold), each for the
   same language or for two languages. The same passage must pass both. A passage is scored
   whole first; if no passage passes that way, each of its sentences is scored on its own, and
   one of them may entail the sentence, because the small model can miss a fact among others.

The entailment model is small and can be wrong, and it reports no contradiction of its own: if
two cited passages disagree and one supports the sentence, it is sent. The prompt, and the
model's following of it, remain the first defence.

A failure stops the answer. The failed sentence is never sent.
"""

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation

from app.adapters.embedding_models import GroundingThresholds
from app.adapters.embeddings import Embedder
from app.adapters.verifier_models import VerifierThresholds
from app.adapters.verifiers import Verifier
from app.ingestion.keywords import MIN_STEM, variants, words
from app.ingestion.normalize import normalize
from app.rag.evidence import content_words
from app.rag.language import ARABIC, LATIN, detect
from app.rag.sentences import split

MARK = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
NUMBER = re.compile(r"\d+(?:[.,:]\d+)*")
THOUSANDS = re.compile(r"\d{1,3}(?:,\d{3})+")
WORD = re.compile(r"\w+")
ENGLISH_WORD = re.compile(r"[a-z]{4,}")
NAME = re.compile(r"\b(?:[A-Z][\w’'-]*|[A-Z]{2,})\b")
LEADING = re.compile(r"^[\s\-*•·\d.)(\"'“‘«]+")
# A name check needs a passage in Latin letters; below this share it is in another script.
LATIN_SHARE = 0.2

NUMBER_WORDS = {
    **{
        w: n
        for n, w in enumerate(
            "zero one two three four five six seven eight nine ten eleven twelve".split()
        )
    },
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "hundred": 100,
    "thousand": 1000,
    # Arabic, as `normalize` leaves them. Words with other common meanings are left out.
    "واحد": 1,
    "واحدة": 1,
    "اثنان": 2,
    "اثنين": 2,
    "اثنتان": 2,
    "اثنتين": 2,
    "ثلاث": 3,
    "ثلاثة": 3,
    "اربع": 4,
    "اربعة": 4,
    "خمس": 5,
    "خمسة": 5,
    "ستة": 6,
    "سبع": 7,
    "سبعة": 7,
    "ثماني": 8,
    "ثمانية": 8,
    "تسع": 9,
    "تسعة": 9,
    "عشرة": 10,
    "عشرون": 20,
    "عشرين": 20,
    "ثلاثون": 30,
    "ثلاثين": 30,
    "مائة": 100,
    "مئة": 100,
    "الف": 1000,
}

# Words an answer adds around its facts, as `normalize` leaves them. Not counted as support.
ANSWER_WORDS = set(
    (
        "yes only each every per within up after before between until over under more less "
        "than both either neither one costs cost open opens closed close takes take need needs "
        "required must allowed available"
    ).split()
    + "نعم لا فقط كل بعد قبل بين خلال اكثر اقل يجب يمكن متاح مطلوب".split()
)

ENGLISH_MONTHS = (
    "january february march april may june july august september october november december"
).split()
ARABIC_MONTHS = {
    **{
        w: n
        for n, w in enumerate(
            "يناير فبراير مارس ابريل مايو يونيو يوليو اغسطس سبتمبر اكتوبر نوفمبر ديسمبر".split(),
            start=1,
        )
    },
    "شباط": 2,
    "اذار": 3,
    "نيسان": 4,
    "ايار": 5,
    "حزيران": 6,
    "تموز": 7,
    "ايلول": 9,
}
ENGLISH_DAYS = "monday tuesday wednesday thursday friday saturday sunday".split()
ARABIC_DAYS = {
    w: n for n, w in enumerate("الاثنين الثلاثاء الاربعاء الخميس الجمعة السبت الاحد".split())
}


@dataclass(frozen=True)
class Passage:
    """A passage given to the model, as [number]."""

    number: int
    text: str
    vector: Sequence[float]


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


def _canonical(token: str) -> str:
    if THOUSANDS.fullmatch(token):
        token = token.replace(",", "")
    if ":" in token:
        # Each part on its own, because a part need not be whole: "127.0.0.1:8000", "1.5:2".
        return ":".join(_canonical(part) for part in token.split(":") if part)
    try:
        return format(Decimal(token.replace(",", ".")).normalize(), "f")
    except InvalidOperation:
        return token


def digits(text: str) -> set[str]:
    """The numbers written in digits."""
    return {_canonical(t) for t in NUMBER.findall(normalize(text))}


def numbers(text: str) -> set[str]:
    found = digits(text)
    for word in WORD.findall(normalize(text)):
        if word in NUMBER_WORDS:
            found.add(str(NUMBER_WORDS[word]))
    return found


def passage_numbers(text: str) -> set[str]:
    found = numbers(text)
    # "8:00" also stands for "8".
    found |= {n.split(":")[0] for n in found if ":" in n}
    return found


def calendar(text: str) -> tuple[set[int], set[int]]:
    """Months and weekdays named in the text. English names count only when capitalised, so
    "you may book" names no month."""
    months, days = set(), set()
    for word in WORD.findall(text):
        if word[:1].isupper():
            lowered = word.lower()
            if lowered in ENGLISH_MONTHS:
                months.add(ENGLISH_MONTHS.index(lowered) + 1)
            if lowered in ENGLISH_DAYS:
                days.add(ENGLISH_DAYS.index(lowered))
    for word in WORD.findall(normalize(text)):
        bare = word[2:] if word.startswith("ال") and word[2:] in ARABIC_MONTHS else word
        bare = word[1:] if word[:1] in "وبف" and word[1:] in ARABIC_DAYS else bare
        if bare in ARABIC_MONTHS:
            months.add(ARABIC_MONTHS[bare])
        if bare in ARABIC_DAYS:
            days.add(ARABIC_DAYS[bare])
    return months, days


def names(sentence: str) -> set[str]:
    """Words that look like names: capitalised words after the first, and all-caps words."""
    text = LEADING.sub("", sentence)
    found = set()
    for match in NAME.finditer(text):
        word = match.group(0).removesuffix("'s").removesuffix("’s")
        start = match.start()
        before = text[:start].rstrip()
        first = not before or before[-1] in '.!?:;\n"“('
        # A single capital that opens a sentence is the article "A", not an all-caps name.
        if word in ("I",) or (first and (len(word) == 1 or not word.isupper())):
            continue
        lowered = word.lower()
        if lowered in ENGLISH_MONTHS or lowered in ENGLISH_DAYS:
            continue
        found.add(normalize(word))
    if ARABIC.search(sentence):
        # In an Arabic sentence every word in Latin letters is a name or a term.
        found |= {normalize(w) for w in re.findall(r"[A-Za-z][\w’'-]*", sentence)}
    return found


def latin_share(text: str) -> float:
    latin, arabic = len(LATIN.findall(text)), len(ARABIC.findall(text))
    return latin / (latin + arabic) if latin + arabic else 0.0


def forms(word: str) -> set[str]:
    """The word, its search variants, and for English its likely forms without a plural, "-ed" or
    "-ing" ending. Two words are one word in two forms when these overlap. Endings that make
    another word ("-er", "-ly", "-ment") and beginnings ("un-") are kept."""
    found = set(variants(word))
    if not ENGLISH_WORD.fullmatch(word):
        return found
    stems: set[str] = set()
    for ending in ("ies", "ied"):
        if word.endswith(ending):
            stems.add(word[:-3] + "y")
    if word.endswith("s") and not word.endswith("ss"):
        stems.add(word[:-1])
        if word.endswith("es"):
            stems.add(word[:-2])
    for ending in ("ed", "ing"):
        if word.endswith(ending):
            bare = word[: -len(ending)]
            stems |= {bare, bare + "e"}
            if len(bare) > MIN_STEM and bare[-1] == bare[-2]:
                stems.add(bare[:-1])
    return found | {s for s in stems if len(s) >= MIN_STEM}


def word_support(claim_words: list[str], passage: str) -> float:
    """The share of the claim's content words the passage holds, in any of their forms."""
    if not claim_words:
        return 1.0
    held = {f for w in words(passage) for f in forms(w)}
    return sum(1 for w in claim_words if not forms(w).isdisjoint(held)) / len(claim_words)


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    size = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / size if size else 0.0


@dataclass(frozen=True)
class Assessment:
    """What the check measured, before any threshold is applied."""

    cited: tuple[int, ...]
    # A failure that no threshold can change, or None.
    code: str | None
    # (cosine, same language) for each cited passage.
    meaning: tuple[tuple[float, bool], ...] = ()
    # The share of the sentence's content words found in the cited passages of its own
    # language. None when no cited passage is in its language: words cannot be compared then.
    support: float | None = None
    # The probability that each cited passage entails the sentence, in the order of `meaning`.
    entailment: tuple[float, ...] = ()


async def assess(
    sentence: str, passages: dict[int, Passage], embedder: Embedder, verifier: Verifier
) -> Assessment:
    cited = tuple(citations(sentence))
    if not cited:
        return Assessment(cited, "no_citation")
    if any(n not in passages for n in cited):
        return Assessment(cited, "unknown_citation")
    claim = without_marks(sentence)
    if not WORD.search(claim):
        return Assessment(cited, "empty_sentence")
    sources = [passages[n] for n in cited]
    joined = "\n".join(p.text for p in sources)

    if not numbers(claim) <= passage_numbers(joined):
        return Assessment(cited, "number_mismatch")
    claim_months, claim_days = calendar(claim)
    source_months, source_days = calendar(joined)
    if not (claim_months <= source_months and claim_days <= source_days):
        return Assessment(cited, "date_mismatch")
    latin_sources = [p for p in sources if latin_share(p.text) >= LATIN_SHARE]
    if latin_sources:
        known = set(WORD.findall(normalize("\n".join(p.text for p in latin_sources))))
        if any(not set(WORD.findall(name)) <= known for name in names(claim)):
            return Assessment(cited, "name_mismatch")

    vector = (await embedder.embed_queries([claim]))[0]
    language = detect(claim)
    meaning = tuple((_cosine(vector, s.vector), detect(s.text) == language) for s in sources)
    own = [s.text for s in sources if detect(s.text) == language]
    support = None
    if own:
        asked = [w for w in content_words(claim) if w not in ANSWER_WORDS]
        support = word_support(asked, "\n".join(own))
    entailment = tuple(await verifier.entailment([s.text for s in sources], claim))
    return Assessment(cited, None, meaning, support, entailment)


def decide(
    assessment: Assessment, limits: GroundingThresholds, proof: VerifierThresholds
) -> Verdict:
    if assessment.code is not None:
        return Verdict(False, assessment.code)
    reworded = assessment.support is not None and assessment.support < limits.min_support
    if reworded and proof.min_entailment_reworded is None:
        return Verdict(False, "words_unsupported")
    code = "words_unsupported" if reworded else "meaning_too_far"
    # strict: a passage without an entailment score is an error, never a pass.
    for (cosine, same), entailed in zip(assessment.meaning, assessment.entailment, strict=True):
        if cosine < (limits.min_meaning if same else limits.min_meaning_cross):
            continue
        if reworded:
            if same and entailed >= max(proof.min_entailment, proof.min_entailment_reworded):
                return Verdict(True, None, assessment.cited)
            continue
        if entailed >= (proof.min_entailment if same else proof.min_entailment_cross):
            return Verdict(True, None, assessment.cited)
        code = "not_entailed"
    return Verdict(False, code)


async def by_sentence(
    assessment: Assessment,
    sentence: str,
    passages: dict[int, Passage],
    limits: GroundingThresholds,
    verifier: Verifier,
) -> Assessment:
    """The assessment with each cited passage's best score: the whole of it, or any one of its
    sentences. A passage below the cosine floor cannot pass, so it is not split."""
    claim = without_marks(sentence)
    best = []
    for number, (cosine, same), whole in zip(
        assessment.cited, assessment.meaning, assessment.entailment, strict=True
    ):
        parts = split(passages[number].text)
        if cosine >= (limits.min_meaning if same else limits.min_meaning_cross) and parts:
            whole = max(whole, *await verifier.entailment(parts, claim))
        best.append(whole)
    return replace(assessment, entailment=tuple(best))


async def check_sentence(
    sentence: str,
    passages: dict[int, Passage],
    embedder: Embedder,
    limits: GroundingThresholds,
    verifier: Verifier,
    proof: VerifierThresholds,
) -> Verdict:
    assessment = await assess(sentence, passages, embedder, verifier)
    verdict = decide(assessment, limits, proof)
    if verdict.code == "not_entailed" or (
        verdict.code == "words_unsupported" and proof.min_entailment_reworded is not None
    ):
        finer = await by_sentence(assessment, sentence, passages, limits, verifier)
        verdict = decide(finer, limits, proof)
    return verdict
