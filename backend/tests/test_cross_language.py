"""The cross-language set (`cross_set`) is what it says it is: its sizes, its facts, and a held-out
part that has not changed. The judge is measured on it by `bench_grounding`."""

from collections import Counter

import pytest

from app.ingestion import chunking
from app.rag.language import detect
from tests import cross_set

DIRECTIONS = ("ar on en", "en on ar")


@pytest.mark.parametrize(
    ("docs", "false", "true"), [(cross_set.TUNING, 60, 60), (cross_set.HELD_OUT, 150, 100)]
)
def test_the_parts_have_the_agreed_sizes(docs, false, true):
    found = cross_set.sentences(docs)
    for direction in DIRECTIONS:
        mine = [s for s in found if s.direction == direction]
        mistakes = Counter(s.mistake for s in mine if s.mistake)
        assert mistakes == dict.fromkeys(cross_set.MISTAKES, false // 6)
        assert sum(s.mistake is None for s in mine) == true


def test_every_fact_is_in_its_document_once_and_in_one_piece():
    docs = cross_set.TUNING | cross_set.HELD_OUT
    pieces = {d: [p.text for p in chunking.passages(cross_set.text(d))] for d in docs}
    anchors = Counter()
    for s in cross_set.sentences(docs):
        assert cross_set.text(s.doc).count(s.anchor) == 1, (s.id, s.anchor)
        assert any(s.anchor in p for p in pieces[s.doc]), s.id
        anchors[s.doc, s.anchor, s.mistake is None] += 1
    assert set(anchors.values()) == {1}


def test_sentences_are_in_the_other_language_and_not_repeated():
    docs = cross_set.TUNING | cross_set.HELD_OUT
    found = cross_set.sentences(docs)
    assert len({s.text for s in found}) == len(found)
    for s in found:
        assert detect(s.text) != docs[s.doc] == detect(cross_set.text(s.doc)), s.id


def test_the_held_out_part_has_not_changed():
    assert cross_set.fingerprint() == cross_set.FINGERPRINT
