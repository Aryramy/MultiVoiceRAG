"""Which language a text is in: Arabic or English, by the letters it uses."""

import re

# Letters only: Arabic-Indic digits, punctuation and diacritics do not make a text Arabic.
ARABIC = re.compile(
    r"[\u0620-\u064a\u066e-\u066f\u0671-\u06d3\u06d5\u06ee-\u06ef\u06fa-\u06fc"
    r"\u0750-\u077f\ufb50-\ufdff\ufe70-\ufefc]"
)
LATIN = re.compile(r"[A-Za-z]")
LANGUAGES = ("en", "ar")


def other(language: str) -> str:
    return next(x for x in LANGUAGES if x != language)


def detect(text: str, fallback: str = "en") -> str:
    """Arabic when Arabic letters are at least as many as Latin ones. English terms inside an
    Arabic question are common, so a few Latin letters do not make it English."""
    arabic = len(ARABIC.findall(text))
    latin = len(LATIN.findall(text))
    if arabic == 0 and latin == 0:
        return fallback if fallback in LANGUAGES else "en"
    return "ar" if arabic >= latin else "en"
