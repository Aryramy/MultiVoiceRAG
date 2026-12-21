"""Keyword terms for search, from the normalised text. Passages and questions use the same rules.

A term is a word of the normalised text, hashed to a number for a sparse vector. Qdrant weighs
each term by how rare it is in the collection (IDF). Collections are per workspace, so one
customer's documents never change how another's are ranked.

Arabic joins some short words to the next one: "و" (and), "ال" (the), "ب", "ل", "ك", "ف". A word
that starts with one of these is indexed as written and also without it, so "والمركز" also
matches "المركز" and "مركز". The word as written is kept, so an exact match still counts more.
Nothing else is cut: removing endings changes meaning too often.
"""

import hashlib
import re

from app.ingestion.normalize import normalize

WORD = re.compile(r"\w+")
ARABIC_LETTER = re.compile(r"[\u0621-\u064a]")
# Longest first. Only taken off when at least three letters are left.
PREFIXES = ("وال", "بال", "فال", "كال", "لل", "ال", "و", "ب", "ل", "ف", "ك")
MIN_STEM = 3
# BM25 saturation for passages. Passage length is capped, so a fixed average is enough.
K1 = 1.2
B = 0.75
AVERAGE_WORDS = 90
# Questions and passages longer than this are cut. Passages are at most 700 characters.
MAX_TERMS = 400


def words(text: str) -> list[str]:
    """The normalised words, in order. Also used by the sentence check."""
    return WORD.findall(normalize(text))


def variants(word: str) -> list[str]:
    """The word, and for Arabic its forms without a joined short word."""
    found = [word]
    if not ARABIC_LETTER.match(word):
        return found
    for prefix in PREFIXES:
        if word.startswith(prefix) and len(word) - len(prefix) >= MIN_STEM:
            stem = word[len(prefix) :]
            found.append(stem)
            # "وال..." also gives "ال..." on the way to the bare word.
            if prefix.endswith("ال") and len(prefix) > 2:
                found.append("ال" + stem)
            break
    return found


def term_id(term: str) -> int:
    # 32 bits: collisions are rare enough that they only add a little noise.
    return int.from_bytes(hashlib.blake2b(term.encode(), digest_size=4).digest(), "big")


def passage_terms(text: str) -> dict[int, float]:
    """Saturated term counts for a passage. Qdrant adds the IDF."""
    counts: dict[int, int] = {}
    found = words(text)[:MAX_TERMS]
    for word in found:
        for term in variants(word):
            key = term_id(term)
            counts[key] = counts.get(key, 0) + 1
    length = max(len(found), 1)
    norm = K1 * (1 - B + B * length / AVERAGE_WORDS)
    return {key: count * (K1 + 1) / (count + norm) for key, count in counts.items()}


def query_terms(text: str) -> dict[int, float]:
    """Each distinct term of a question once."""
    terms: dict[int, float] = {}
    for word in words(text)[:MAX_TERMS]:
        for term in variants(word):
            terms[term_id(term)] = 1.0
    return terms
