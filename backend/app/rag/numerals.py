"""The numbers a text names, in digits or in words, in English and Arabic.

The sentence check asks whether every number of a sentence is in the cited passage, also when one
of them writes "15" and the other "خمس عشرة". Digits of both scripts are the same, compounds are
read as one number ("twenty-four", "مئة وخمسون"), and an Arabic dual of a unit of time is a two
("يومين" is "two days").

`numbers` is what a sentence claims. `passage_numbers` is what a passage offers, and is wider:
words with a second meaning count there only, and "ساعة" or "an hour" also offers a one. So an
unclear word can never be the reason to stop a sentence.

Not read: clock times and other ordinals in words ("الثامنة", "third"), duals of other nouns,
fractions, and conversions (48 hours are not two days).
"""

import re
from decimal import Decimal, InvalidOperation

from app.ingestion.normalize import normalize

THOUSANDS = re.compile(r"\d{1,3}(?:,\d{3})+")
TOKEN = re.compile(r"\d+(?:[.,:]\d+)*|[^\W\d_]+")

ENGLISH = {
    **{
        w: n
        for n, w in enumerate(
            (
                "zero one two three four five six seven eight nine ten eleven twelve thirteen "
                "fourteen fifteen sixteen seventeen eighteen nineteen"
            ).split()
        )
    },
    **{
        w: n * 10
        for n, w in enumerate(
            "twenty thirty forty fifty sixty seventy eighty ninety".split(), start=2
        )
    },
    "hundred": 100,
    "thousand": 1000,
    "million": 1_000_000,
}


def _table(rows: dict[int, str]) -> dict[str, int]:
    return {word: value for value, forms in rows.items() for word in forms.split()}


# Arabic words as `normalize` leaves them.
ARABIC = _table(
    {
        1: "واحد واحدة",
        2: "اثنان اثنين اثنتان اثنتين",
        3: "ثلاث ثلاثة",
        4: "اربع اربعة",
        5: "خمس خمسة",
        6: "ستة",
        7: "سبع سبعة",
        8: "ثماني ثمانية",
        9: "تسع تسعة",
        10: "عشرة",
        20: "عشرون عشرين",
        30: "ثلاثون ثلاثين",
        40: "اربعون اربعين",
        50: "خمسون خمسين",
        60: "ستون ستين",
        70: "سبعون سبعين",
        80: "ثمانون ثمانين",
        90: "تسعون تسعين",
        100: "مئة مائة",
        200: "مئتان مئتين مئتي مائتان مائتين مائتي",
        300: "ثلاثمئة ثلاثمائة",
        400: "اربعمئة اربعمائة",
        500: "خمسمئة خمسمائة",
        600: "ستمئة ستمائة",
        700: "سبعمئة سبعمائة",
        800: "ثمانمئة ثمانمائة ثمانيمئة ثمانيمائة",
        900: "تسعمئة تسعمائة",
        1000: "الف الفا الاف",
        2000: "الفان الفين الفي",
        1_000_000: "مليون مليونا ملايين",
    }
)
# Also "six", "eight" and "ten", but each has another meaning or is cut short.
UNCLEAR = _table({6: "ست", 8: "ثمان", 10: "عشر"})
# These are a number only before "عشر" (11 to 19, counted or as an ordinal) or before "وعشرين"
# and the other tens ("الخامس والعشرين", the 25th).
BEFORE_TEN = UNCLEAR | _table(
    {
        1: "احد احدى حادي حادية",
        2: "اثنا اثني اثنتا اثنتي ثاني ثانية",
        3: "ثالث ثالثة",
        4: "رابع رابعة",
        5: "خامس خامسة",
        6: "سادس سادسة",
        7: "سابع سابعة",
        8: "ثامن ثامنة",
        9: "تاسع تاسعة",
    }
)
TEN = ("عشر", "عشرة")
# "twenty-fifth"; alone, "second" and "third" are not read.
ENGLISH_ORDINALS = {
    w: n
    for n, w in enumerate(
        "first second third fourth fifth sixth seventh eighth ninth".split(), start=1
    )
}
SCALES = (1000, 1_000_000)
JOINED = ("وال", "بال", "ال", "و", "ف", "ب", "ل", "ك")
# With "ال" these are Monday and "per cent", not numbers.
NOT_DEFINITE = {"اثنين", "مئة", "مائة"}

DUALS = set(
    (
        "ثانيتان ثانيتين دقيقتان دقيقتين ساعتان ساعتين يومان يومين ليلتان ليلتين اسبوعان "
        "اسبوعين شهران شهرين سنتان سنتين عامان عامين مرتان مرتين"
    ).split()
)
# "يومي عمل", two working days. Alone, "يومي" is "daily".
DUALS_OF_WORK = {"يومي", "ساعتي", "اسبوعي"}
WORK = "عمل"
SINGLE = set(
    "دقيقة ساعة يوم يوما ليلة اسبوع اسبوعا شهر شهرا سنة مرة "
    "minute hour day night evening week month year".split()
)
ARTICLES = {"a", "an", "per", "each", "every"}
# "المرة الواحدة" is "each time", and "الواحدة" is also one o'clock: offered, never claimed.
DEFINITE_ONE = ("الواحد", "الواحدة")
PARTS = {"half", "quarter", "نصف", "ربع", "ثلث"}

Token = tuple[str, bool]


def _canonical(token: str) -> str:
    if THOUSANDS.fullmatch(token):
        token = token.replace(",", "")
    if ":" in token:
        # Each part on its own: "08:00" is "8:00", and "127.0.0.1:80" must not fail.
        return ":".join(_canonical(part) for part in token.split(":") if part)
    try:
        return format(Decimal(token.replace(",", ".")).normalize(), "f")
    except InvalidOperation:
        return token


def _tokens(text: str) -> list[Token]:
    """Each number or word, and whether only a space or a hyphen parts it from the one before."""
    found, end = [], None
    for match in TOKEN.finditer(text):
        near = end is not None and text[end : match.start()] in (" ", "-")
        found.append((match.group(0), near))
        end = match.end()
    return found


def _bare(word: str, table: set[str] | dict[str, int]) -> str | None:
    """The word as the table has it, without an Arabic short word joined to its front."""
    if word in table:
        return word
    for prefix in JOINED:
        rest = word.removeprefix(prefix)
        if rest != word and rest in table:
            return None if prefix.endswith("ال") and rest in NOT_DEFINITE else rest
    return None


def _joined_ten(word: str) -> int | None:
    """20 to 90 after "and", as in "خمسة وعشرون" and "الخامس والعشرين"."""
    if not word.startswith("و"):
        return None
    value = ARABIC.get(word[1:].removeprefix("ال"), 0)
    return value if 20 <= value < 100 else None


def _start(tokens: list[Token], at: int) -> tuple[int, bool] | None:
    """The value of the first word of a number, and whether it is Arabic."""
    word = tokens[at][0]
    if word in ENGLISH:
        return ENGLISH[word], False
    following = tokens[at + 1] if at + 1 < len(tokens) else ("", False)
    if following[1] and following[0] in TEN and (bare := _bare(word, BEFORE_TEN)):
        return BEFORE_TEN[bare], True
    if following[1] and _joined_ten(following[0]) and (bare := _bare(word, BEFORE_TEN)):
        return BEFORE_TEN[bare], True
    bare = _bare(word, ARABIC)
    return (ARABIC[bare], True) if bare else None


def _number(tokens: list[Token], at: int) -> tuple[int, int] | None:
    """The number in words, or in digits with a scale ("5 thousand"), that starts here, and where
    the next token is."""
    first = tokens[at][0]
    if first.isdigit():
        value, arabic, digits = int(first), True, True
        size = 0
    else:
        start = _start(tokens, at)
        if start is None:
            return None
        (value, arabic), digits = start, False
        size = value
    # `group` is the part below a thousand; `size` is the value of the word read last.
    total, group = (value, 0) if value in (*SCALES, 2000) and not digits else (0, value)
    at += 1
    while at < len(tokens) and tokens[at][1]:
        word, step, joined = tokens[at][0], 1, False
        if word == "and" and size >= 100 and at + 1 < len(tokens) and tokens[at + 1][1]:
            after = tokens[at + 2][0] if at + 2 < len(tokens) else ""
            if ENGLISH.get(after, 0) >= 100:
                break  # "one hundred and two hundred" are two numbers.
            word, step, joined = tokens[at + 1][0], 2, True
        if word in ENGLISH:
            value, arabic = ENGLISH[word], False
        elif word in ARABIC:
            value, arabic = ARABIC[word], True
        elif word.startswith("و") and word[1:] in ARABIC:
            value, arabic, joined = ARABIC[word[1:]], True, True
        elif ten := _joined_ten(word):
            value, arabic, joined = ten, True, True
        elif word == "عشر":
            value, arabic = 10, True
        elif word in ENGLISH_ORDINALS and 20 <= size < 100:
            value, arabic = ENGLISH_ORDINALS[word], False
        else:
            break
        # English may leave out "and" after a hundred or a thousand; Arabic never does.
        follows = joined or not arabic
        low = 0 < size < 10 and not digits
        if value in SCALES and group and not joined and (not total or value < total):
            total, group, digits = total + group * value, 0, False
        elif digits:
            break
        elif value == 10 and arabic and low and not joined:
            group += 10
        elif value == 100 and low and group < 10 and not joined:
            group *= 100
        elif 100 <= value < 1000 and total and not group and follows:
            group = value
        elif 20 <= value < 100 and arabic and low and joined:
            group += value
        elif value < 100 and size >= 100 and follows:
            group += value
        elif 0 < value < 10 and not arabic and 20 <= size < 100 and not joined:
            group += value
        else:
            break
        size = value
        at += step
    return None if digits else (total + group, at)


def _read(text: str, offered: bool) -> set[str]:
    tokens = _tokens(normalize(text))
    found: set[str] = set()
    at, after_number = 0, False
    while at < len(tokens):
        word, near = tokens[at]
        before = tokens[at - 1][0] if at and near else ""
        following, close = tokens[at + 1] if at + 1 < len(tokens) else ("", False)
        read = None if word == "one" and before == "no" else _number(tokens, at)
        if read and read == (1, at + 1) and word.endswith(DEFINITE_ONE) and not offered:
            read = None
        if read:
            found.add(str(read[0]))
            at, after_number = read[1], True
            continue
        if word[0].isdigit():
            found.add(_canonical(word))
            at, after_number = at + 1, True
            continue
        if _bare(word, DUALS) or (close and following == WORK and _bare(word, DUALS_OF_WORK)):
            found.add("2")
        elif offered:
            if bare := _bare(word, UNCLEAR):
                found.add(str(UNCLEAR[bare]))
            elif word in ("once", "twice"):
                found.add("1" if word == "once" else "2")
            elif _is_single(tokens, at, before, after_number and near):
                found.add("1")
        at, after_number = at + 1, False
    return found


def _is_single(tokens: list[Token], at: int, before: str, counted: bool) -> bool:
    """One unit of time without the word "one": "an hour", "ساعة". Not "15 يوما", "half an hour"
    or "يوم الجمعة"."""
    word = tokens[at][0]
    if word.isascii():
        earlier = tokens[at - 2][0] if at > 1 else ""
        return word in SINGLE and before in ARTICLES and earlier not in PARTS
    following, close = tokens[at + 1] if at + 1 < len(tokens) else ("", False)
    bare = _bare(word, SINGLE)
    definite = bare is not None and word.removesuffix(bare).endswith("ال")
    named = close and following.startswith("ال")
    return bool(bare) and not (definite or named or counted or before in PARTS)


def numbers(text: str) -> set[str]:
    """Every number the text states."""
    return _read(text, offered=False)


def passage_numbers(text: str) -> set[str]:
    """Every number a sentence about this text may state."""
    found = _read(text, offered=True)
    # "8:00" also stands for "8".
    return found | {n.split(":")[0] for n in found if ":" in n}
