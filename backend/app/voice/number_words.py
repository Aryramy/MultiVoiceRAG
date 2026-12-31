"""Figures -> spoken words in English and Arabic, for voices that misread digits.

    speak_numbers("Total: $14,250.50, up 18.4%", "en")
    # Total: fourteen thousand two hundred fifty dollars and fifty cents, up eighteen point four percent

Covers amounts, percentages, dates, times, ranges, phone numbers, versions, reference codes, common units and plain
numbers. Standard library only. Text in other languages is returned unchanged.
"""

from __future__ import annotations

import re
from collections.abc import Callable

_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬٪", "01234567890123456789.,%")
_LATIN = re.compile(r"[A-Za-z]")
_ARABIC = re.compile(r"[\u0620-\u064a]")
_OTHER = re.compile(r"[ٹڈڑںےۓہھ\u0904-\u0939\u0958-\u0961]")  # Urdu-only letters, Devanagari

# ------------------------------------------------------------------------------------------------------------- patterns

_NUM = r"(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?"
_SCALES = {
    "k": 10**3,
    "thousand": 10**3,
    "ألف": 10**3,
    "آلاف": 10**3,
    "m": 10**6,
    "mn": 10**6,
    "million": 10**6,
    "مليون": 10**6,
    "ملايين": 10**6,
    "b": 10**9,
    "bn": 10**9,
    "billion": 10**9,
    "مليار": 10**9,
    "مليارات": 10**9,
    "t": 10**12,
    "trillion": 10**12,
    "تريليون": 10**12,
}
_SCALE = r"(?:\s?(?P<scale>thousand|million|billion|trillion|bn|mn|[KkMmBbT]|ألف|آلاف|ملايين|مليون|مليارات|مليار|تريليون)(?![^\W\d_]))?"
_SYMBOLS = {
    "US$": "USD",
    "$": "USD",
    "€": "EUR",
    "£": "GBP",
    "₹": "INR",
    "¥": "JPY",
    "﷼": "SAR",
    "ر.س": "SAR",
    "د.إ": "AED",
}
_CODES = "USD|EUR|GBP|SAR|AED|QAR|KWD|BHD|OMR|JOD|EGP|INR|PKR|JPY"
_SYMBOL = "|".join(re.escape(s) for s in _SYMBOLS)
_CUR = rf"(?:{_SYMBOL}|\b(?:{_CODES})(?![A-Za-z]))"

_PHONE = re.compile(
    r"(?<![\w.,/-])(?:\+\d[\d\- ()]{6,}\d|\(\d{3}\) ?\d{3}[ -]\d{4}|\d{3}[ -]\d{3}[ -]\d{4}|\d(?:-\d{2,4}){3}"
    r"|\d{4}(?:[ -]\d{4}){2,}|0\d{1,3}[ -]\d{3,4}[ -]?\d{3,4}|0\d{8,})(?![\w-])"
)
_ISO_DATE = re.compile(r"(?<!\d)((?:19|20)\d\d)-(0?[1-9]|1[0-2])-(0?[1-9]|[12]\d|3[01])(?!\d)")
_DATE = re.compile(r"(?<![\d./-])(\d{1,2})([/.-])(\d{1,2})\2((?:19|20)\d\d)(?!\d)")
_DOTTED = re.compile(r"(?<![\d.])(?:\d+(?:\.\d+){2,}|(?<=\b[vV])\d+\.\d+)(?!\d)")
_CODE = re.compile(r"(?<![\w-])([A-Za-z]{1,12})[-_](\d+(?:[-_]\d+)*)(?![\w%]|[.,]\d)")
_TIME_RANGE = re.compile(r"(:\d\d(?:\s?[AaPp]\.?[Mm]\.?)?|\d\s?[AaPp][Mm])\s?[-–—]\s?(?=\d)")
_TIME = re.compile(
    r"(?<![\d:.,])([01]?\d|2[0-3]):([0-5]\d)(?![\d:])(?:\s?([AaPp])(?:\.[Mm]\.|[Mm]\b))?"
)
_RANGE = re.compile(
    rf"(?<![\d.,-])(?P<c1>{_CUR}\s?)?(?P<a>{_NUM})(?P<u>%|[KkMBT])?\s?[-–—]\s?(?P<c2>{_CUR}\s?)?(?P<b>{_NUM})(?![\d-])"
)
_MONEY = re.compile(
    rf"(?P<cur>{_CUR})\s?(?P<num>{_NUM}){_SCALE}(?:\s?(?:{_CODES})\b)?"
    rf"|(?<!\d)(?P<num2>{_NUM}){_SCALE.replace('<scale>', '<scale2>')}\s?(?P<cur2>{_CUR})"
)
_PERCENT = re.compile(rf"(?<!\d)({_NUM})\s?%")
_SCALED = re.compile(
    rf"(?<!\d)({_NUM})(?:\s?(thousand|million|billion|trillion)\b|([KkMB])(?![A-Za-z]))"
)
_PLAIN = re.compile(_NUM)


def _value(num: str):
    """ "14,250.50" -> (14250, "50")"""
    whole, _, frac = num.replace(",", "").partition(".")
    return int(whole), frac


def _groups(digits: str) -> list[str]:
    """A long digit string in the groups people read it in: threes, with the remainder on the last group."""
    if len(digits) <= 4:
        return [digits]
    out = [digits[i : i + 3] for i in range(0, len(digits), 3)]
    if len(out[-1]) < 2:
        out[-2:] = [out[-2] + out[-1]]
    return out


class _Speaker:
    """The rules both languages share. A subclass supplies the words."""

    minus = plus = to = number = ""
    comma = ", "
    before: dict = {}  # symbol in front of a number -> words

    def cardinal(self, n: int, noun: str = "") -> str:
        raise NotImplementedError

    def digits(self, s: str) -> str:
        raise NotImplementedError

    def decimal(self, whole: int, frac: str) -> str:
        raise NotImplementedError

    def money(self, whole: int, frac: str, scale: int, currency: str) -> str:
        raise NotImplementedError

    def date(self, year: int, month: int, day: int) -> str:
        raise NotImplementedError

    def slash_date(self, a: int, b: int, year: int) -> str:
        raise NotImplementedError

    def time(self, hour: int, minute: int, half: str, rest: str) -> str:
        raise NotImplementedError

    def percent(self, words: str) -> str:
        raise NotImplementedError

    def dotted(self, groups: list[str]) -> str:
        raise NotImplementedError

    def integer(self, s: str, rest: str) -> str:
        """An undecorated whole number, which may be a year or an identifier. rest: the text after it."""
        return self.cardinal(int(s))

    def early(self, text: str) -> str:
        """Language-specific forms that must go before the shared ones."""
        return text

    def late(self, text: str) -> str:
        """Language-specific forms after amounts and percentages, before plain numbers."""
        return text

    # -------------------------------------------------------------------------------------------------------- shared

    @staticmethod
    def sub(pattern, fn: Callable, text: str) -> str:
        """Substitute, keeping the words apart from letters the digits were attached to (Q4, 5GB). Arabic prefixes stay
        attached: و15 is one spoken word."""

        def replace(m):
            words = fn(m)
            if words is None:
                return m.group(0)
            before, after = m.string[m.start() - 1 : m.start()], m.string[m.end() : m.end() + 1]
            left = " " if re.match(r"[A-Za-z,،:]", before) else ""
            right = " " if after.isalpha() else ""
            return left + words + right

        return re.sub(pattern, replace, text)

    def amount(self, num: str) -> str:
        whole, frac = _value(num)
        return self.decimal(whole, frac) if frac else self.cardinal(whole)

    def long_digits(self, s: str) -> str:
        return self.comma.join(self.digits(g) for g in _groups(s))

    def _phone(self, m):
        raw = m.group(0)
        groups = re.findall(r"\d+", raw)
        if len(groups) == 1:
            groups = _groups(groups[0])
        return (self.plus + " " if raw[0] == "+" else "") + self.comma.join(
            self.digits(g) for g in groups
        )

    def _code(self, m):
        def part(s):
            if s[0] == "0" and len(s) > 1 or len(s) > 4:
                return self.long_digits(s)
            return self.integer(s, "")

        return m.group(1) + " " + self.comma.join(part(s) for s in re.split(r"[-_]", m.group(2)))

    def _range(self, m):
        a, b = float(m["a"].replace(",", "")), float(m["b"].replace(",", ""))
        if (
            a >= b
            and not (m["u"] or m["c2"])
            or re.match(r"0\d", m["b"])
            or (m["c2"] and not m["c1"])
        ):
            return None
        currency = m["c1"] or ""
        if currency and m["u"]:  # $500K-$1M: each side is an amount of its own
            return f"{currency}{m['a']}{m['u']} {self.to} {currency}{m['b']}"
        return f"{m['a']}{m['u'] or ''} {self.to} {currency}{m['b']}"  # $10-20 -> 10 to $20

    def _money(self, m):
        num, scale, cur = m["num"] or m["num2"], m["scale"] or m["scale2"], m["cur"] or m["cur2"]
        whole, frac = _value(num)
        return self.money(
            whole, frac, _SCALES[scale.lower()] if scale else 1, _SYMBOLS.get(cur, cur)
        )

    def _plain(self, m):
        s = m.group(0)
        if "," in s or "." in s:
            return self.amount(s)
        if s[0] == "0" and len(s) > 1 or len(s) >= 7 and not s.endswith("000") or len(s) > 15:
            return self.long_digits(s)
        return self.integer(s, m.string[m.end() :])

    def __call__(self, text: str) -> str:
        sub = self.sub
        text = sub(_PHONE, self._phone, text)
        text = sub(_ISO_DATE, lambda m: self.date(int(m[1]), int(m[2]), int(m[3])), text)
        text = sub(_DATE, lambda m: self.slash_date(int(m[1]), int(m[3]), int(m[4])), text)
        text = self.early(text)
        text = sub(_DOTTED, lambda m: self.dotted(m.group(0).split(".")), text)
        text = sub(_CODE, self._code, text)
        text = _TIME_RANGE.sub(rf"\1 {self.to} ", text)
        text = sub(
            _TIME,
            lambda m: self.time(int(m[1]), int(m[2]), (m[3] or "").lower(), m.string[m.end() :]),
            text,
        )
        text = _RANGE.sub(lambda m: self._range(m) or m.group(0), text)
        for symbol, words in self.before.items():
            text = re.sub(
                rf"(?<!\w){re.escape(symbol)}\s?(?=[-+]?(?:{_CUR}\s?)?\d)", words + " ", text
            )
        text = re.sub(rf"(?<![\w)])[-−](?=(?:{_CUR}\s?)?\d)", self.minus + " ", text)
        text = re.sub(rf"(?<!\w)\+(?=(?:{_CUR}\s?)?\d)", self.plus + " ", text)
        text = re.sub(r"(?<!\w)#(?=\d)", self.number + " ", text)
        text = sub(_MONEY, self._money, text)
        text = sub(_PERCENT, lambda m: self.percent(self.amount(m[1])), text)
        text = self.late(text)
        return sub(_PLAIN, self._plain, text)


# -------------------------------------------------------------------------------------------------------------- English

_EN_ONES = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen"
).split()
_EN_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
_EN_SCALES = [(10**12, "trillion"), (10**9, "billion"), (10**6, "million"), (1000, "thousand")]
_EN_ORDINALS = {
    "one": "first",
    "two": "second",
    "three": "third",
    "five": "fifth",
    "eight": "eighth",
    "nine": "ninth",
    "twelve": "twelfth",
}
_EN_MONTHS = (
    "January February March April May June July August September October November December"
).split()
_EN_CURRENCIES = {  # one, many, hundredth, hundredths, decimals of the small unit
    "USD": ("dollar", "dollars", "cent", "cents", 2),
    "EUR": ("euro", "euros", "cent", "cents", 2),
    "GBP": ("pound", "pounds", "penny", "pence", 2),
    "SAR": ("Saudi riyal", "Saudi riyals", "halala", "halalas", 2),
    "AED": ("dirham", "dirhams", "fils", "fils", 2),
    "QAR": ("Qatari riyal", "Qatari riyals", "dirham", "dirhams", 2),
    "KWD": ("Kuwaiti dinar", "Kuwaiti dinars", "fils", "fils", 3),
    "BHD": ("Bahraini dinar", "Bahraini dinars", "fils", "fils", 3),
    "OMR": ("Omani riyal", "Omani riyals", "baisa", "baisa", 3),
    "JOD": ("Jordanian dinar", "Jordanian dinars", "fils", "fils", 3),
    "EGP": ("Egyptian pound", "Egyptian pounds", "piaster", "piasters", 2),
    "INR": ("rupee", "rupees", "paisa", "paise", 2),
    "PKR": ("Pakistani rupee", "Pakistani rupees", "paisa", "paise", 2),
    "JPY": ("yen", "yen", "", "", 0),
}
_EN_UNITS = {
    "ms": "millisecond",
    "sec": "second",
    "secs": "second",
    "s": "second",
    "min": "minute",
    "mins": "minute",
    "hr": "hour",
    "hrs": "hour",
    "h": "hour",
    "KB": "kilobyte",
    "MB": "megabyte",
    "GB": "gigabyte",
    "TB": "terabyte",
    "kg": "kilogram",
    "km": "kilometer",
    "cm": "centimeter",
    "mm": "millimeter",
    "px": "pixel",
}
_EN_FIXED_UNITS = {
    "GHz": "gigahertz",
    "MHz": "megahertz",
    "kHz": "kilohertz",
    "Hz": "hertz",
    "Kbps": "kilobits per second",
    "Mbps": "megabits per second",
    "Gbps": "gigabits per second",
    "°C": "degrees Celsius",
    "°F": "degrees Fahrenheit",
    "°": "degrees",
}
_EN_PER = {
    "mo": "month",
    "yr": "year",
    "hr": "hour",
    "min": "minute",
    "sec": "second",
    "s": "second",
    "h": "hour",
}
_EN_FRACTIONS = {
    "1/2": "one half",
    "1/3": "one third",
    "2/3": "two thirds",
    "1/4": "one quarter",
    "3/4": "three quarters",
}

_EN_MONTH = (
    "("
    + "|".join(
        rf"{m[:3]}(?:{m[3:]})?" if m != "September" else "Sep(?:tember|t)?" for m in _EN_MONTHS
    )
    + r")\b\.?"
)
_EN_MONTH_DAY = re.compile(
    rf"\b{_EN_MONTH}\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+((?:19|20)\d\d))?(?![\w%:]|[.,/]\d)"
)
_EN_DAY_MONTH = re.compile(
    rf"(?<![\d.,])(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_EN_MONTH}(?:,?\s+((?:19|20)\d\d))?(?![\w%:]|[.,/]\d)"
)
_EN_MONTH_YEAR = re.compile(rf"\b{_EN_MONTH}(?=\s+(?:19|20)\d\d\b)")
_EN_PER_UNIT = re.compile(
    r"(?<=[\dKMB%])\s?/\s?(month|mo|year|yr|week|day|hour|hr|h|minute|min|second|sec|s|user|seat|agent|"
    r"person|license|unit|request|call|token|GB|TB)\b(?:/(month|mo|year|yr|week|day))?"
)
_EN_UNIT = re.compile(
    rf"(?<!\d)({_NUM})\s?({'|'.join(sorted(map(re.escape, [*_EN_UNITS, *_EN_FIXED_UNITS]), key=len, reverse=True))})(?![A-Za-z])"
)


class _English(_Speaker):
    minus, plus, to, number = "minus", "plus", "to", "number"
    before = {
        "~": "about",
        "≈": "about",
        "≥": "at least",
        "≤": "at most",
        ">=": "at least",
        "<=": "at most",
        ">": "more than",
        "<": "less than",
    }

    def cardinal(self, n, noun=""):
        if n >= 10**15:
            return self.long_digits(str(n))
        words = []
        for size, name in _EN_SCALES:
            m, n = divmod(n, size)
            if m:
                words += [self.cardinal(m), name]
        h, n = divmod(n, 100)
        if h:
            words += [_EN_ONES[h], "hundred"]
        if n >= 20:
            words.append(_EN_TENS[n // 10] + ("-" + _EN_ONES[n % 10] if n % 10 else ""))
        elif n or not words:
            words.append(_EN_ONES[n])
        return " ".join(words)

    def ordinal(self, n: int) -> str:
        head, last = re.fullmatch(r"(.*?)([a-z]+)", self.cardinal(n)).groups()
        return head + (
            _EN_ORDINALS.get(last) or (last[:-1] + "ieth" if last.endswith("y") else last + "th")
        )

    def digits(self, s):
        return " ".join(_EN_ONES[int(d)] for d in s)

    def decimal(self, whole, frac):
        return f"{self.cardinal(whole)} point {self.digits(frac)}"

    def percent(self, words):
        return words + " percent"

    def year(self, y: int) -> str:
        if y % 1000 < 10:
            return self.cardinal(y)
        rest = y % 100
        return (
            self.cardinal(y // 100)
            + " "
            + (
                "hundred"
                if not rest
                else "oh " + _EN_ONES[rest]
                if rest < 10
                else self.cardinal(rest)
            )
        )

    def money(self, whole, frac, scale, currency):
        one, many, small, smalls, places = _EN_CURRENCIES[currency]
        if scale > 1:
            name = next(n for s, n in _EN_SCALES if s == scale)
            return f"{self.decimal(whole, frac) if frac else self.cardinal(whole)} {name} {many}"
        if len(frac) > places and frac.strip("0"):  # $0.0035
            return f"{self.decimal(whole, frac)} {many}"
        cents = int(frac[:places].ljust(places, "0") or 0) if places else 0
        parts = []
        if whole or not cents:
            parts.append(f"{self.cardinal(whole)} {one if whole == 1 else many}")
        if cents:
            parts.append(f"{self.cardinal(cents)} {small if cents == 1 else smalls}")
        return " and ".join(parts)

    def date(self, year, month, day):
        return f"{_EN_MONTHS[month - 1]} {self.ordinal(day)}" + (
            f", {self.year(year)}" if year else ""
        )

    def slash_date(self, a, b, year):
        if a > 12 >= b > 0:
            return self.date(year, b, a)
        if b > 12 >= a > 0 and b < 32 or a == b and 0 < a <= 12:
            return self.date(year, a, b)
        return f"{self.cardinal(a)}, {self.cardinal(b)}, {self.year(year)}"  # 05/06/2026: day or month first is unknown

    def time(self, hour, minute, half, rest):
        if not half and (hour > 12 or hour == 0):
            half = "p" if hour > 12 else "a"
        words = self.cardinal((hour - 1) % 12 + 1)
        if minute:
            words += " " + ("oh " if minute < 10 else "") + self.cardinal(minute)
        elif not half:
            words += " o'clock"
        return words + (f" {half.upper()}M" if half else "")

    def dotted(self, groups):
        if len(groups) == 4:  # an IP address
            return " dot ".join(self.digits(g) for g in groups)
        return " point ".join(self.cardinal(int(g)) for g in groups)

    def integer(self, s, rest):
        n = int(s)
        return self.year(n) if 1900 <= n <= 2099 else self.cardinal(n)

    def early(self, text):
        def month(name):
            return next(i for i, m in enumerate(_EN_MONTHS, 1) if m[:3] == name[:3])

        def date(m, name, day):
            return self.date(int(m[3] or 0), month(name), int(day)) if 1 <= int(day) <= 31 else None

        text = self.sub(_EN_MONTH_DAY, lambda m: date(m, m[1], m[2]), text)
        text = self.sub(_EN_DAY_MONTH, lambda m: date(m, m[2], m[1]), text)
        text = _EN_MONTH_YEAR.sub(lambda m: _EN_MONTHS[month(m[1]) - 1], text)
        text = self.sub(r"(?<![\d/])24/7(?![\d/])", lambda m: "twenty-four seven", text)
        text = self.sub(
            r"(?<![\d/.])[123]/[234](?![\d/])", lambda m: _EN_FRACTIONS.get(m.group(0)), text
        )
        text = re.sub(r"\b[vV](?=\d+\.\d)", "version ", text)
        text = self.sub(
            r"(?<=version )\d+\.\d+(?![\d.]*\.\d)",
            lambda m: self.dotted(m.group(0).split(".")),
            text,
        )
        return _EN_PER_UNIT.sub(
            lambda m: "".join(f" per {_EN_PER.get(u, u)}" for u in m.groups() if u), text
        )

    def late(self, text):
        def unit(m):
            words, u = self.amount(m[1]), m[2]
            return (
                f"{words} {_EN_FIXED_UNITS.get(u) or _EN_UNITS[u] + ('' if m[1] == '1' else 's')}"
            )

        def decade(m):
            words = self.year(int(m[1])) if len(m[1]) == 4 else self.cardinal(int(m[1]))
            return words[:-1] + "ies" if words.endswith("y") else words + "s"

        text = self.sub(r"(?<![\d.,])((?:19|20)?[2-9]0|(?:19|20)[01]0)s\b", decade, text)
        text = self.sub(
            r"(?<![\d.])(\d{1,3}(?:,\d{3})+|\d+)(?:st|nd|rd|th)\b",
            lambda m: self.ordinal(_value(m[1])[0]),
            text,
        )
        text = self.sub(
            _SCALED,
            lambda m: (
                f"{self.amount(m[1])} {m[2] or dict(k='thousand', m='million', b='billion')[m[3].lower()]}"
            ),
            text,
        )
        text = self.sub(_EN_UNIT, unit, text)
        text = re.sub(r"(?<=\d)\s?[x×]\s?(?=\d)", " by ", text)
        text = re.sub(r"(?<=\d)[x×](?!\w)", " times", text)
        text = re.sub(r"(?<=\d)\+(?!\w)", " plus", text)
        return re.sub(r"(?<=\d)/(?=\d)", " slash ", text)


# --------------------------------------------------------------------------------------------------------------- Arabic
# Spoken standard Arabic in the oblique forms (اثنين، عشرين، ألفين), which is how figures are normally read aloud.

_AR_ONES = [
    "صفر",
    "واحد",
    "اثنين",
    "ثلاثة",
    "أربعة",
    "خمسة",
    "ستة",
    "سبعة",
    "ثمانية",
    "تسعة",
    "عشرة",
]
_AR_ONES_FEM = ["صفر", "واحدة", "اثنتين", "ثلاث", "أربع", "خمس", "ست", "سبع", "ثماني", "تسع", "عشر"]
_AR_TENS = ["", "", "عشرين", "ثلاثين", "أربعين", "خمسين", "ستين", "سبعين", "ثمانين", "تسعين"]
_AR_HUNDREDS = [
    "",
    "مئة",
    "مئتين",
    "ثلاثمئة",
    "أربعمئة",
    "خمسمئة",
    "ستمئة",
    "سبعمئة",
    "ثمانمئة",
    "تسعمئة",
]
_AR_SCALES = [
    (10**12, "تريليون", "تريليونين", "تريليونات", "تريليونًا"),
    (10**9, "مليار", "مليارين", "مليارات", "مليارًا"),
    (10**6, "مليون", "مليونين", "ملايين", "مليونًا"),
    (1000, "ألف", "ألفين", "آلاف", "ألفًا"),
]
_AR_MONTHS = "يناير فبراير مارس أبريل مايو يونيو يوليو أغسطس سبتمبر أكتوبر نوفمبر ديسمبر".split()
_AR_HOURS = (
    "الواحدة,الثانية,الثالثة,الرابعة,الخامسة,السادسة,السابعة,الثامنة,التاسعة,العاشرة,الحادية عشرة,"
    "الثانية عشرة"
).split(",")
# one, two, 3 to 10, 11 to 99, feminine
_AR_DOLLAR, _AR_CENT = (
    ("دولار", "دولارين", "دولارات", "دولارًا", False),
    ("سنت", "سنتين", "سنتات", "سنتًا", False),
)
_AR_RIYAL, _AR_DIRHAM = (
    ("ريال", "ريالين", "ريالات", "ريالًا", False),
    ("درهم", "درهمين", "دراهم", "درهمًا", False),
)
_AR_DINAR, _AR_FILS = (
    ("دينار", "دينارين", "دنانير", "دينارًا", False),
    ("فلس", "فلسين", "فلوس", "فلسًا", False),
)
_AR_POUND, _AR_RUPEE = (
    ("جنيه", "جنيهين", "جنيهات", "جنيهًا", False),
    ("روبية", "روبيتين", "روبيات", "روبية", True),
)
_AR_HALALA, _AR_BAISA = (
    ("هللة", "هللتين", "هللات", "هللة", True),
    ("بيسة", "بيستين", "بيسات", "بيسة", True),
)
_AR_PIASTER, _AR_PENNY = (
    ("قرش", "قرشين", "قروش", "قرشًا", False),
    ("بنس", "بنسين", "بنسات", "بنسًا", False),
)
_AR_PAISA, _AR_EURO = ("بيسة", "بيستين", "بيسات", "بيسة", True), ("يورو",) * 4 + (False,)
_AR_CURRENCIES = {
    "USD": (_AR_DOLLAR, _AR_CENT, 2),
    "EUR": (_AR_EURO, _AR_CENT, 2),
    "GBP": (
        ("جنيه إسترليني", "جنيهين إسترلينيين", "جنيهات إسترلينية", "جنيهًا إسترلينيًا", False),
        _AR_PENNY,
        2,
    ),
    "SAR": (_AR_RIYAL, _AR_HALALA, 2),
    "AED": (_AR_DIRHAM, _AR_FILS, 2),
    "QAR": (_AR_RIYAL, _AR_DIRHAM, 2),
    "KWD": (_AR_DINAR, _AR_FILS, 3),
    "BHD": (_AR_DINAR, _AR_FILS, 3),
    "OMR": (_AR_RIYAL, _AR_BAISA, 3),
    "JOD": (_AR_DINAR, _AR_FILS, 3),
    "EGP": (_AR_POUND, _AR_PIASTER, 2),
    "INR": (_AR_RUPEE, _AR_PAISA, 2),
    "PKR": (_AR_RUPEE, _AR_PAISA, 2),
    "JPY": (("ين",) * 4 + (False,), None, 0),
}
_AR_MINUTE = ("دقيقة", "دقيقتين", "دقائق", "دقيقة", True)
_AR_UNITS = {
    "ms": "ملي ثانية",
    "KB": "كيلوبايت",
    "MB": "ميجابايت",
    "GB": "جيجابايت",
    "TB": "تيرابايت",
    "kg": "كيلوجرام",
    "km": "كيلومتر",
    "cm": "سنتيمتر",
    "mm": "مليمتر",
    "GHz": "جيجاهرتز",
    "MHz": "ميجاهرتز",
    "Mbps": "ميجابت في الثانية",
    "Gbps": "جيجابت في الثانية",
    "°C": "درجة مئوية",
    "°": "درجة",
}
_AR_UNIT = re.compile(
    rf"(?<!\d)({_NUM})\s?({'|'.join(sorted(map(re.escape, _AR_UNITS), key=len, reverse=True))})(?![A-Za-z])"
)
# Plurals of common feminine nouns; singulars are recognised by their ة. The noun's gender changes the number: خمس دقائق
_AR_FEMININE = set(
    "دقائق ساعات سنوات ثوان ثواني ثوانٍ مرات صفحات خدمات شركات خطوات نقاط فئات درجات نسخ حالات مراحل ليال "
    "ليالي غرف وثائق رسائل تذاكر خطط سياسات وحدات عمليات معاملات بطاقات مناطق مدن دول لغات كلمات".split()
)


class _Arabic(_Speaker):
    minus, plus, to, number = "سالب", "زائد", "إلى", "رقم"
    comma = "، "
    before = {
        "~": "حوالي",
        "≈": "حوالي",
        "≥": "على الأقل",
        "≤": "على الأكثر",
        ">=": "على الأقل",
        "<=": "على الأكثر",
        ">": "أكثر من",
        "<": "أقل من",
    }

    def cardinal(self, n, noun="", feminine=False):
        if n >= 10**15:
            return self.long_digits(str(n))
        ones = _AR_ONES_FEM if feminine else _AR_ONES
        if n == 0:
            return ones[0]
        words = []
        for size, one, two, few, many in _AR_SCALES:
            m, n = divmod(n, size)
            if m == 1:
                words.append(one)
            elif m == 2:
                words.append(two)
            elif m:
                last = m % 100
                words.append(
                    self.cardinal(m)
                    + " "
                    + (few if 3 <= last <= 10 else many if last > 10 and n else one)
                )
        h, n = divmod(n, 100)
        if h:
            words.append(_AR_HUNDREDS[h])
        if 11 <= n <= 19:
            ten = "عشرة" if feminine else "عشر"
            unit = {11: "إحدى" if feminine else "أحد", 12: "اثنتي" if feminine else "اثني"}.get(
                n
            ) or ones[n - 10]
            words.append(f"{unit} {ten}")
        elif 0 < n <= 10:
            words.append(ones[n])
        elif n:
            words += [ones[n % 10]] * bool(n % 10) + [_AR_TENS[n // 10]]
        return " و".join(words)

    def count(self, n: int, noun) -> str:
        """A number with its noun in the right form: ثلاثة دولارات، خمسين دولارًا، مئتي دولار."""
        one, two, few, many, feminine = noun
        if n == 1:
            return f"{one} {'واحدة' if feminine else 'واحد'}"
        if n == 2:
            return two
        words, last = self.cardinal(n, feminine=feminine), n % 100
        if last == 0:
            words = re.sub(r"(مئت|ألف|مليون|مليار|تريليون)ين$", r"\1ي", words)
        return f"{words} {few if 3 <= last <= 10 else many if last > 10 else one}"

    def digits(self, s):
        return " ".join(_AR_ONES[int(d)] for d in s)

    def decimal(self, whole, frac):
        spelled = self.digits(frac) if frac[0] == "0" or len(frac) > 2 else self.cardinal(int(frac))
        return f"{self.cardinal(whole)} فاصلة {spelled}"

    def percent(self, words):
        return words + " بالمئة"

    def money(self, whole, frac, scale, currency):
        noun, small, places = _AR_CURRENCIES[currency]
        if scale > 1:
            if not frac:
                return self.count(whole * scale, noun)
            return f"{self.decimal(whole, frac)} {next(s[1] for s in _AR_SCALES if s[0] == scale)} {noun[0]}"
        if len(frac) > places and frac.strip("0"):
            return f"{self.decimal(whole, frac)} {noun[0]}"
        cents = int(frac[:places].ljust(places, "0") or 0) if places else 0
        parts = (
            [self.count(whole, noun) if whole else f"صفر {noun[0]}"] if whole or not cents else []
        )
        if cents:
            parts.append(self.count(cents, small))
        return " و".join(parts)

    def date(self, year, month, day):
        return f"{self.cardinal(day)} {_AR_MONTHS[month - 1]} {self.cardinal(year)}"

    def slash_date(self, a, b, year):  # day first, as written in Arabic, unless that is impossible
        day, month = (a, b) if b <= 12 else (b, a)
        if not (1 <= month <= 12 and 1 <= day <= 31):
            return self.comma.join(map(self.cardinal, (a, b, year)))
        return self.date(year, month, day)

    def time(self, hour, minute, half, rest):
        if (
            not half
            and (hour > 12 or hour == 0)
            and not re.match(r"\s*(?:صباح|مساء|ظهر|عصر|ليل|[صم](?!\w))", rest)
        ):
            half = "p" if hour > 12 else "a"
        words = _AR_HOURS[(hour - 1) % 12]
        if minute:
            words += " و" + {15: "الربع", 30: "النصف"}.get(minute, self.count(minute, _AR_MINUTE))
        return words + {"a": " صباحًا", "p": " مساءً", "": ""}[half]

    def dotted(self, groups):
        return " نقطة ".join(
            self.digits(g) if len(groups) == 4 else self.cardinal(int(g)) for g in groups
        )

    def integer(self, s, rest):
        noun = re.match(r"\s*([\u0620-\u0652]+)", rest)
        word = re.sub(r"[\u064b\u064c\u064e-\u0652]", "", noun[1]) if noun else ""
        return self.cardinal(int(s), feminine=word.endswith("ة") or word in _AR_FEMININE)

    def early(self, text):
        text = self.sub(
            r"(?<=الساعة )(?:1[0-2]|[1-9])(?![\d:.,/%-])",
            lambda m: _AR_HOURS[int(m.group(0)) - 1],
            text,
        )
        return self.sub(r"(?<![\d/])24/7(?![\d/])", lambda m: "أربعة وعشرين على سبعة", text)

    def late(self, text):
        scales = {
            "k": "ألف",
            "thousand": "ألف",
            "m": "مليون",
            "million": "مليون",
            "b": "مليار",
            "billion": "مليار",
            "trillion": "تريليون",
        }

        def scaled(m):
            whole, frac = _value(m[1])
            name = (m[2] or m[3]).lower()
            return (
                f"{self.decimal(whole, frac)} {scales[name]}"
                if frac
                else self.cardinal(whole * _SCALES[name])
            )

        text = self.sub(_SCALED, scaled, text)
        text = self.sub(_AR_UNIT, lambda m: f"{self.amount(m[1])} {_AR_UNITS[m[2]]}", text)
        text = re.sub(r"(?<=\d)\+(?!\w)", " أو أكثر", text)
        return re.sub(r"(?<=\d)/(?=\d)", " على ", text)


_SPEAKERS = {"en": _English(), "ar": _Arabic()}
_SEGMENT = re.compile(r"((?<=[.!?؟…])\s+|\n+)")


def _script(text: str) -> str | None:
    latin, arabic = len(_LATIN.findall(text)), len(_ARABIC.findall(text))
    return None if not latin and not arabic else "ar" if arabic >= latin else "en"


def speak_numbers(text: str, lang: str) -> str:
    """lang: "en", "ar", or "na" for a mixed text, where each sentence is read in the language of its own script."""
    if lang == "na" and not _OTHER.search(text):
        parts, current = _SEGMENT.split(text), _script(text) or "en"
        for i, part in enumerate(parts):
            current = _script(part) or current
            parts[i] = speak_numbers(part, current)
        return "".join(parts)
    if lang not in _SPEAKERS or not re.search(r"\d", text):
        return text
    return _SPEAKERS[lang](text.translate(_ARABIC_DIGITS))
