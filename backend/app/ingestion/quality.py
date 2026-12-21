"""Is extracted text usable? Text being present does not make it so.

Always judge the raw text, before any normalising: NFKC turns presentation forms back into
ordinary letters and would hide the very problem this looks for.
"""

import re
import unicodedata
from enum import StrEnum


class Quality(StrEnum):
    GOOD = "good"
    # No text and no pictures: a page that is really empty.
    BLANK = "blank"
    # Pictures with little or no text: probably a scan.
    LOW_TEXT = "low_text"
    PRESENTATION_FORMS = "presentation_forms"
    REVERSED_ARABIC = "reversed_arabic"
    BROKEN_ENCODING = "broken_encoding"


NEEDS_OCR = frozenset(
    {
        Quality.LOW_TEXT,
        Quality.PRESENTATION_FORMS,
        Quality.REVERSED_ARABIC,
        Quality.BROKEN_ENCODING,
    }
)

# A page with pictures and fewer letters than this is treated as a scan.
MIN_LETTERS_WITH_PICTURES = 50
# Shares of the letters on a page.
MAX_BROKEN_SHARE = 0.02
MAX_MOJIBAKE_SHARE = 0.1
MAX_PRESENTATION_SHARE = 0.2
MIN_WORDS_FOR_ORDER = 4

ARABIC = re.compile(r"[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff\ufb50-\ufdff\ufe70-\ufeff]")
PRESENTATION = re.compile(r"[\ufb50-\ufdff\ufe70-\ufeff]")
# UTF-8 read as Windows-1252: Arabic turns into Ø or Ù plus a symbol, accents into Ã plus one.
MOJIBAKE = re.compile(
    r"[ÃØÙÚÛ][\u0080-\u00bf\u0152\u0153\u0160\u0161\u0178\u017d\u017e\u0192\u02c6\u02dc"
    r"\u2013-\u203a\u20ac\u2122]"
)
ARABIC_WORD = re.compile(r"[\u0621-\u064a\u0671-\u06d3]+")
MARKS = re.compile(r"[\u0610-\u061a\u0640\u064b-\u065f\u0670\u06d6-\u06ed]")


def assess(text: str, has_pictures: bool = False) -> Quality:
    # Digits count: a page of figures is not empty.
    letters = sum(1 for c in text if c.isalnum())
    broken = sum(1 for c in text if _is_broken(c))
    if letters == 0 and broken == 0:
        return Quality.LOW_TEXT if has_pictures else Quality.BLANK
    if broken > MAX_BROKEN_SHARE * (letters + broken):
        return Quality.BROKEN_ENCODING
    mojibake = len(MOJIBAKE.findall(text))
    if mojibake >= 3 and 2 * mojibake > MAX_MOJIBAKE_SHARE * letters:
        return Quality.BROKEN_ENCODING
    arabic = len(ARABIC.findall(text))
    if arabic and len(PRESENTATION.findall(text)) > MAX_PRESENTATION_SHARE * arabic:
        return Quality.PRESENTATION_FORMS
    if arabic and _reversed(text):
        return Quality.REVERSED_ARABIC
    if has_pictures and letters < MIN_LETTERS_WITH_PICTURES:
        return Quality.LOW_TEXT
    return Quality.GOOD


def _is_broken(character: str) -> bool:
    if character in "\n\t":
        return False
    if character == "\ufffd":
        return True
    # Private-use characters are what PDF fonts without a text map often give.
    return unicodedata.category(character) in ("Co", "Cc", "Cs")


def _reversed(text: str) -> bool:
    """Arabic stored in visual order reads backwards when extracted.

    ة and ى only ever end a word, so a word starting with one is strong evidence. Without
    them, the article ال turned backwards into a final لا decides, but only clearly: many
    ordinary words end in لا, such as أولا and مثلا.
    """
    words = ARABIC_WORD.findall(MARKS.sub("", text))
    if len(words) < MIN_WORDS_FOR_ORDER:
        return False
    final = ("ة", "ى")
    ends = sum(len(w) > 1 and w.endswith(final) for w in words)
    starts = sum(len(w) > 1 and w.startswith(final) for w in words)
    if ends + starts >= 2:
        return starts > ends
    article = sum(len(w) > 3 and w.startswith("ال") for w in words)
    backwards_article = sum(len(w) > 3 and w.endswith("لا") for w in words)
    return backwards_article >= 3 and backwards_article > 2 * article
