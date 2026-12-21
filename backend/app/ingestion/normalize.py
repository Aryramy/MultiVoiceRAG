"""Search text. The same function must be applied to documents and to questions.

Used for keyword search only. Display, citations and the LLM always get the original text.

Only differences that do not change meaning are removed: presentation forms, diacritics,
tatweel, alef forms, digit styles, case, and invisible marks. Letters that distinguish words
stay apart: ة and ه, ى and ي, ؤ and و, ئ and ي. Test any change against the bilingual set.
"""

import re
import unicodedata

DIACRITICS = re.compile(
    r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06dc\u06df-\u06e8\u06ea-\u06ed]"
)
TATWEEL = "\u0640"
ALEF = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا"})
DIGITS = str.maketrans(
    {
        **{chr(0x0660 + n): str(n) for n in range(10)},
        **{chr(0x06F0 + n): str(n) for n in range(10)},
        "٫": ".",
        "٬": ",",
    }
)
SPACES = re.compile(r"\s+")


def normalize(text: str) -> str:
    # NFKC first: it turns presentation forms into ordinary letters and splits ligatures.
    text = unicodedata.normalize("NFKC", text)
    # Invisible marks: direction controls, joiners, the byte-order mark.
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    text = DIACRITICS.sub("", text).replace(TATWEEL, "")
    text = text.translate(ALEF).translate(DIGITS).casefold()
    return SPACES.sub(" ", text).strip()
