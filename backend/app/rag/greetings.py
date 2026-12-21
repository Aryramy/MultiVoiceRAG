"""The fast path: greetings, thanks and goodbyes, answered with a fixed text and no search.

Only a whole message that is one of the phrases below takes it, after normalising and dropping
punctuation and emoji. A question mark, a digit or any other word sends the message through the
full pipeline, so nothing that asks for information can get an answer here. The reply is fixed
(app.rag.replies) and makes no factual claim.
"""

import re

from app.ingestion.normalize import normalize

MAX_CHARS = 60
NOT_A_LETTER = re.compile(r"[^\w\s]|\d|_")
SPACES = re.compile(r"\s+")

# Written as `normalize` leaves them: no diacritics, plain alef, lower case.
PHRASES = {
    "greeting": {
        "hi",
        "hello",
        "hey",
        "hi there",
        "hello there",
        "hey there",
        "good morning",
        "good afternoon",
        "good evening",
        "greetings",
        "salam",
        "salaam",
        "assalamu alaikum",
        "مرحبا",
        "مرحبا بك",
        "اهلا",
        "اهلا وسهلا",
        "هلا",
        "السلام عليكم",
        "السلام عليكم ورحمة الله",
        "السلام عليكم ورحمة الله وبركاته",
        "وعليكم السلام",
        "صباح الخير",
        "صباح النور",
        "مساء الخير",
        "مساء النور",
    },
    "thanks": {
        "thanks",
        "thank you",
        "thanks a lot",
        "thank you very much",
        "thank you so much",
        "many thanks",
        "ok thanks",
        "ok thank you",
        "great thanks",
        "cheers",
        "شكرا",
        "شكرا لك",
        "شكرا جزيلا",
        "شكرا كثيرا",
        "مشكور",
        "يعطيك العافية",
        "الله يعطيك العافية",
        "تسلم",
    },
    "goodbye": {
        "bye",
        "goodbye",
        "good bye",
        "bye bye",
        "see you",
        "see you later",
        "take care",
        "مع السلامة",
        "الى اللقاء",
        "وداعا",
        "باي",
    },
}


def greeting_kind(text: str) -> str | None:
    """The kind of fixed reply: greeting, thanks or goodbye. None for anything else."""
    if "?" in text or "؟" in text or len(text) > MAX_CHARS * 2:
        return None
    normalised = normalize(text)
    if any(c.isdigit() for c in normalised):
        return None
    cleaned = SPACES.sub(" ", NOT_A_LETTER.sub(" ", normalised)).strip()
    if not cleaned or len(cleaned) > MAX_CHARS:
        return None
    for kind, phrases in PHRASES.items():
        if cleaned in phrases:
            return kind
    return None
