"""Numbers in words and digits, in both languages (F033)."""

import pytest

from app.rag.numerals import numbers, passage_numbers


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("within 15 days", {"15"}),
        ("خلال ١٥ يوما", {"15"}),
        ("خلال خمسة عشر يوما", {"15"}),
        ("بخمس عشرة دقيقة", {"15"}),
        ("fifteen minutes", {"15"}),
        ("twenty-four hours", {"24"}),
        ("twenty four hours", {"24"}),
        ("أربع وعشرون ساعة", {"24"}),
        ("٢٤ ساعة", {"24"}),
        ("one hundred and fifty", {"150"}),
        ("مئة وخمسون", {"150"}),
        ("مائة وخمسين", {"150"}),
        ("two thousand five hundred", {"2500"}),
        ("ألفان وخمسمئة", {"2500"}),
        ("ثلاثة آلاف", {"3000"}),
        ("5 thousand", {"5000"}),
        ("٥ آلاف", {"5000"}),
        ("1,200 and ١٬٢٠٠", {"1200"}),
        ("within two days", {"2"}),
        ("خلال يومين", {"2"}),
        ("خلال ٢ يوم", {"2"}),
        ("قبل ساعتين من الموعد", {"2"}),
        ("يومي عمل", {"2"}),
        ("دون الثانية عشرة", {"12"}),
        ("one hundred and two hundred", {"100", "200"}),
        ("two or three days", {"2", "3"}),
        ("يومان أو ثلاثة أيام", {"2", "3"}),
        ("من خمسة إلى عشرة أيام", {"5", "10"}),
        ("08:30", {"8:30"}),
        ("a ratio of 1.5:2", {"1.5:2"}),
        ("http://127.0.0.1:8000", {"127.0.0.1:8000"}),
        ("اليوم الخامس والعشرين", {"25"}),
        ("الحادي والعشرين من مارس", {"21"}),
        ("الأربع والعشرين ساعة", {"24"}),
        ("the twenty-fifth", {"25"}),
        ("مرة واحدة", {"1"}),
        # Words that only look like numbers.
        ("في المرة الواحدة", set()),
        ("no one may enter", set()),
        ("يوم الاثنين", set()),
        ("التقرير اليومي", set()),
        ("عشرون بالمئة", {"20"}),
    ],
)
def test_a_number_is_the_same_in_words_and_digits(text, expected):
    assert numbers(text) == expected


@pytest.mark.parametrize(
    ("sentence", "passage"),
    [
        ("Reply within two days.", "يرد المعلم خلال يومين."),
        ("يرد المعلم خلال يومين.", "Teachers reply within 2 days."),
        ("One hour before the lesson.", "يرسل الرابط قبل الدرس بساعة."),
        ("ساعة واحدة قبل الدرس.", "The link is sent an hour before the lesson."),
        ("Fifteen minutes.", "خمس عشرة دقيقة"),
        ("خمس عشرة دقيقة", "15 minutes"),
        ("It opens at 8.", "يفتح الساعة ٨:٠٠"),
    ],
)
def test_the_same_number_passes_across_languages(sentence, passage):
    assert numbers(sentence) <= passage_numbers(passage)


@pytest.mark.parametrize(
    ("sentence", "passage"),
    [
        ("Reply within three days.", "يرد المعلم خلال يومين."),
        ("يرد المعلم خلال يومين.", "Teachers reply within 3 days."),
        ("Five minutes.", "خمس عشرة دقيقة"),
        ("Ten minutes.", "خمس عشرة دقيقة"),
        ("خمس دقائق", "fifteen minutes"),
        ("Four hours.", "أربع وعشرون ساعة"),
        ("Twenty hours.", "twenty-four hours"),
        ("It costs 100.", "مئة وخمسون"),
        ("It takes one day.", "يستغرق ١٥ يوما"),
        ("It takes one hour.", "It takes half an hour."),
        ("It takes one day.", "يفتح يوم الجمعة"),
        ("It takes two days.", "التقرير اليومي"),
    ],
)
def test_a_different_number_is_still_stopped(sentence, passage):
    assert not numbers(sentence) <= passage_numbers(passage)


def test_the_same_time_is_the_same_number():
    assert numbers("opens at 08:00") == numbers("يفتح الساعة ٨:٠٠")
