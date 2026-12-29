"""Numbers, dates and names in a question, compared with what a model made of it.

Only a completed or a translated question is compared here (app.rag.followup, app.rag.translate).
Nothing in an answer is: that is the judge's work (app.rag.grounding).
"""

import re
from decimal import Decimal, InvalidOperation

from app.ingestion.normalize import normalize
from app.rag.language import ARABIC

NUMBER = re.compile(r"\d+(?:[.,:]\d+)*")
THOUSANDS = re.compile(r"\d{1,3}(?:,\d{3})+")
WORD = re.compile(r"\w+")
NAME = re.compile(r"\b(?:[A-Z][\w’'-]*|[A-Z]{2,})\b")
LEADING = re.compile(r"^[\s\-*•·\d.)(\"'“‘«]+")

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
