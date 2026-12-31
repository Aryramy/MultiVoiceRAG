"""Figures as the local speech model says them (app.voice.number_words)."""

import re

import pytest

from app.voice.number_words import speak_numbers

ENGLISH = {
    # amounts
    "$14,250.50": "fourteen thousand two hundred fifty dollars and fifty cents",
    "It costs $5.": "It costs five dollars.",
    "$1": "one dollar",
    "$1.01": "one dollar and one cent",
    "$0.99": "ninety-nine cents",
    "$0": "zero dollars",
    "$100.00": "one hundred dollars",
    "$12.5": "twelve dollars and fifty cents",
    "$0.0035": "zero point zero zero three five dollars",
    "$1.2M": "one point two million dollars",
    "$1.2 million": "one point two million dollars",
    "$500K": "five hundred thousand dollars",
    "-$500": "minus five hundred dollars",
    "$100 USD": "one hundred dollars",
    "£20.01": "twenty pounds and one penny",
    "€1,000": "one thousand euros",
    "SAR 14,250.50": "fourteen thousand two hundred fifty Saudi riyals and fifty halalas",
    "300 AED": "three hundred dirhams",
    "KWD 2.250": "two Kuwaiti dinars and two hundred fifty fils",
    "$49/month": "forty-nine dollars per month",
    "$20/user/month": "twenty dollars per user per month",
    "$10-$20": "ten to twenty dollars",
    "$10–20": "ten to twenty dollars",
    "$10-20M": "ten to twenty million dollars",
    "$500K-$1M": "five hundred thousand dollars to one million dollars",
    # percentages and ranges
    "99.9%": "ninety-nine point nine percent",
    "up 18.4%": "up eighteen point four percent",
    "-5%": "minus five percent",
    "10-15%": "ten to fifteen percent",
    "5 - 10 days": "five to ten days",
    "+3%": "plus three percent",
    ">99.95%": "more than ninety-nine point nine five percent",
    "~30 users": "about thirty users",
    # dates and years
    "Dec 30, 2026": "December thirtieth, twenty twenty-six",
    "due Dec. 30, 2026.": "due December thirtieth, twenty twenty-six.",
    "December 30": "December thirtieth",
    "on March 1st, we": "on March first, we",
    "30 December 2026": "December thirtieth, twenty twenty-six",
    "Sept 2025": "September twenty twenty-five",
    "2026-12-30": "December thirtieth, twenty twenty-six",
    "12/30/2026": "December thirtieth, twenty twenty-six",
    "30/12/2026": "December thirtieth, twenty twenty-six",
    "05/06/2026": "five, six, twenty twenty-six",
    "in 2005": "in two thousand five",
    "in 1905": "in nineteen oh five",
    "2024-2025": "twenty twenty-four to twenty twenty-five",
    "the 1990s": "the nineteen nineties",
    "You may 5 times": "You may five times",
    # times
    "3:30 PM": "three thirty PM",
    "9:00 a.m. today": "nine AM today",
    "15:30": "three thirty PM",
    "10:05": "ten oh five",
    "9:00": "nine o'clock",
    "9:00-17:00": "nine o'clock to five PM",
    "3PM": "three PM",
    "24/7 support": "twenty-four seven support",
    # numbers and identifiers
    "1,234,567": "one million two hundred thirty-four thousand five hundred sixty-seven",
    "0": "zero",
    "1000000": "one million",
    "0.05": "zero point zero five",
    "1, 2 and 3": "one, two and three",
    "1,2,3": "one, two, three",
    "1st, 2nd, 23rd and 40th": "first, second, twenty-third and fortieth",
    "Q4 and Q3": "Q four and Q three",
    "GPT-4": "GPT four",
    "INV-2024-0012": "INV twenty twenty-four, zero zero one two",
    "v2.1": "version two point one",
    "v2.10.3": "version two point ten point three",
    "192.168.1.1": "one nine two dot one six eight dot one dot one",
    "+966 50 123 4567": "plus nine six six, five zero, one two three, four five six seven",
    "1-800-555-0199": "one, eight zero zero, five five five, zero one nine nine",
    "920012345": "nine two zero, zero one two, three four five",
    "ticket #42": "ticket number forty-two",
    "500GB": "five hundred gigabytes",
    "250 ms": "two hundred fifty milliseconds",
    "1 GB": "one gigabyte",
    "3x faster": "three times faster",
    "1920x1080": "nineteen twenty by one thousand eighty",
    "10K users": "ten thousand users",
    "2.5 million": "two point five million",
    "50+ teams": "fifty plus teams",
    "3/4 of": "three quarters of",
    "No figures here.": "No figures here.",
}
ARABIC = {
    "بنسبة 99.9% شهريًا": "بنسبة تسعة وتسعين فاصلة تسعة بالمئة شهريًا",
    "15 دقيقة كحد أقصى": "خمس عشرة دقيقة كحد أقصى",
    "5 دقائق": "خمس دقائق",
    "15 يومًا": "خمسة عشر يومًا",
    "$14,250.50": "أربعة عشر ألفًا ومئتين وخمسين دولارًا وخمسين سنتًا",
    "14,250.50 SAR": "أربعة عشر ألفًا ومئتين وخمسين ريالًا وخمسين هللة",
    "١٤٬٢٥٠٫٥٠ ر.س": "أربعة عشر ألفًا ومئتين وخمسين ريالًا وخمسين هللة",
    "$1": "دولار واحد",
    "$2": "دولارين",
    "$5": "خمسة دولارات",
    "$200": "مئتي دولار",
    "$15,000": "خمسة عشر ألف دولار",
    "$1.2M": "واحد فاصلة اثنين مليون دولار",
    "$5 مليون": "خمسة ملايين دولار",
    "٢٥٪": "خمسة وعشرين بالمئة",
    "10-15%": "عشرة إلى خمسة عشر بالمئة",
    "3.05": "ثلاثة فاصلة صفر خمسة",
    "30 ديسمبر 2026": "ثلاثين ديسمبر ألفين وستة وعشرين",
    "30/12/2026": "ثلاثين ديسمبر ألفين وستة وعشرين",
    "2026-12-30": "ثلاثين ديسمبر ألفين وستة وعشرين",
    "الساعة 9:00 صباحًا": "الساعة التاسعة صباحًا",
    "الساعة 9 صباحًا": "الساعة التاسعة صباحًا",
    "الساعة 15:30": "الساعة الثالثة والنصف مساءً",
    "الساعة 10:05": "الساعة العاشرة وخمس دقائق",
    "و15 موظفًا": "وخمسة عشر موظفًا",
    "3000 طلب": "ثلاثة آلاف طلب",
    "1,234,567": "مليون ومئتين وأربعة وثلاثين ألفًا وخمسمئة وسبعة وستين",
    "0501234567": "صفر خمسة صفر، واحد اثنين ثلاثة، أربعة خمسة ستة سبعة",
    "500GB": "خمسمئة جيجابايت",
}
OTHER = [
    ("Pay $5 now. ادفع 5% الآن.", "na", "Pay five dollars now. ادفع خمسة بالمئة الآن."),
    ("Il coûte 5 euros", "fr", "Il coûte 5 euros"),
    ("यह 5 है", "hi", "यह 5 है"),
    ("یہ 5 روپے ہے", "na", "یہ 5 روپے ہے"),
]

CASES = [
    *((text, "en", words) for text, words in ENGLISH.items()),
    *((text, "ar", words) for text, words in ARABIC.items()),
    *OTHER,
]


@pytest.mark.parametrize(("text", "language", "words"), CASES)
def test_figures_become_words(text, language, words):
    assert speak_numbers(text, language) == words
    if language in ("en", "ar"):
        assert not re.search(r"\d", words)
