"""Arabic text quality, search normalisation and passages. All text here is made up."""

import pytest

from app.ingestion.chunking import MAX_CHARS, OVERLAP_CHARS, passages
from app.ingestion.normalize import normalize
from app.ingestion.quality import NEEDS_OCR, Quality, assess
from tests import samples

ARABIC = "ذهب الطالب إلى المدرسة في الصباح الباكر مع صديقه وقرأ الدرس كاملا"
ENGLISH = "The clinic opens at eight in the morning from Sunday to Thursday."
# The same words as presentation forms, the way some PDF writers store Arabic.
FORMS = "ﻣﺮﺣﺒﺎ ﺑﺎﻟﻌﺎﻟﻢ ﻭﺍﻫﻼ ﺑﻜﻢ ﻓﻲ ﺍﻟﻌﻴﺎﺩﺓ"


# Quality


@pytest.mark.parametrize(
    ("text", "pictures", "expected"),
    [
        (ARABIC, False, Quality.GOOD),
        (ENGLISH, False, Quality.GOOD),
        (f"{ENGLISH}\n{ARABIC}", False, Quality.GOOD),
        ("123 456 789 2024", False, Quality.GOOD),
        ("", False, Quality.BLANK),
        ("  \n\t ", False, Quality.BLANK),
        ("", True, Quality.LOW_TEXT),
        ("Page 3", True, Quality.LOW_TEXT),
        (f"{ENGLISH} {ENGLISH}", True, Quality.GOOD),
        (FORMS, False, Quality.PRESENTATION_FORMS),
        (ARABIC[::-1], False, Quality.REVERSED_ARABIC),
        # No ة or ى at all: the article alone decides.
        ("شرح المعلم الدرس في الفصل الكبير"[::-1], False, Quality.REVERSED_ARABIC),
        (ENGLISH.replace("e", "\ufffd"), False, Quality.BROKEN_ENCODING),
        ("\ue000\ue001\ue002 " * 20, False, Quality.BROKEN_ENCODING),
        # UTF-8 Arabic read as Windows-1252.
        (ARABIC.encode().decode("cp1252", errors="replace"), False, Quality.BROKEN_ENCODING),
        (ARABIC.encode().decode("latin-1"), False, Quality.BROKEN_ENCODING),
    ],
)
def test_quality(text, pictures, expected):
    assert assess(text, pictures) is expected


def test_presentation_forms_are_caught_before_normalising_hides_them():
    """NFKC turns them into plain letters, so the check must see the raw text."""
    assert assess(FORMS) is Quality.PRESENTATION_FORMS
    assert assess(normalize(FORMS)) is Quality.GOOD


def test_ordinary_words_ending_in_la_are_not_taken_for_reversed_text():
    assert assess("قال المعلم أولا ثم قرأ الطالب الدرس مثلا وفعلا كان سهلا") is Quality.GOOD


def test_only_unusable_pages_need_ocr():
    assert Quality.GOOD not in NEEDS_OCR and Quality.BLANK not in NEEDS_OCR
    assert {Quality.PRESENTATION_FORMS, Quality.REVERSED_ARABIC} <= NEEDS_OCR


# Normalisation


@pytest.mark.parametrize(
    ("original", "expected"),
    [
        ("مُحَمَّدٌ", "محمد"),
        ("الكتـــاب", "الكتاب"),
        ("أحمد إبراهيم آمنة ٱلله", "احمد ابراهيم امنة الله"),
        ("رقم ٣٤٥ و ۶۷", "رقم 345 و 67"),
        ("٣٫٥", "3.5"),
        ("ﻣﺮﺣﺒﺎ", "مرحبا"),
        ("ﷲ", "الله"),
        ("Hello  WORLD\n", "hello world"),
        ("\u200fمرحبا\u200e", "مرحبا"),
    ],
)
def test_normalize(original, expected):
    assert normalize(original) == expected


@pytest.mark.parametrize(
    ("one", "other"),
    [("مدرسة", "مدرسه"), ("على", "علي"), ("مؤمن", "مومن"), ("قائد", "قايد")],
)
def test_letters_that_change_meaning_stay_apart(one, other):
    assert normalize(one) != normalize(other)


def test_documents_and_questions_meet_in_the_middle():
    assert normalize("ما هي مَواعِيد العيادة؟") in normalize("مواعيد العيادة: ما هي مواعيد العيادة؟")


# Passages


def test_short_page_is_one_passage_unchanged():
    assert [p.text for p in passages(f"  {ARABIC}  ")] == [ARABIC]
    assert passages("   ") == []


def test_long_paragraph_is_cut_at_sentences_with_overlap():
    text = samples.long_text(6000).replace("\n\n", " ")
    found = passages(text)
    assert len(found) > 5
    for passage in found:
        assert len(passage.text) <= MAX_CHARS
        assert passage.text in text
    for earlier, later in zip(found, found[1:], strict=False):
        # The next passage repeats the end of this one.
        assert later.text[:20] in earlier.text[-OVERLAP_CHARS - 20 :]
    words = {w for p in found for w in p.text.split()}
    assert words == set(text.split())
    assert [p.ordinal for p in found] == list(range(len(found)))


def test_breaks_respect_arabic_punctuation_and_decimals():
    sentence = "كم سعر الكشف؟ السعر 3.5 دينار للزيارة الواحدة. "
    found = passages(sentence * 40)
    assert all(p.text.endswith(("؟", ".")) for p in found)
    assert not any(p.text.startswith("5") for p in found)


def test_a_huge_word_is_cut_hard_rather_than_dropped():
    text = "x" * (MAX_CHARS * 2 + 5)
    found = passages(text)
    assert "".join(p.text for p in found) == text
