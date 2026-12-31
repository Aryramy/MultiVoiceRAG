"""A checked sentence as the speech model on this server needs it: without markup, with figures in
words, and in pieces of one language each.

Only what is spoken changes. The text on the screen, what is saved and what was checked stay as they
are. Speech providers get the sentence as it is: they do this themselves.
"""

import re
import textwrap
from dataclasses import dataclass

from app.rag.sentences import split
from app.voice.number_words import speak_numbers

ENGLISH, ARABIC = "en", "ar"
# The model's own name for a text of mixed or unknown language.
MIXED = "na"

# A longer sentence is spoken in parts, so its first sound does not wait for all of it. Cut only
# after a comma, semicolon or colon, and only once figures are words, so no figure is ever cut.
MAX_PIECE_CHARS = 90
MIN_PIECE_CHARS = 25
# Without any such mark the model's own limit decides, and the cut is between two words.
MODEL_LIMIT_CHARS = 300

_LETTER = re.compile(r"[^\W\d_]")
_LATIN = re.compile(r"[A-Za-zÀ-ɏ]")
_ARABIC = re.compile(r"[\u0620-\u064a]")
# Letters of other languages in Arabic script, which the model does not know.
_NOT_ARABIC = re.compile(r"[ٹڈڑںےۓہھ]")
_CLAUSE = re.compile(r"(?<=[,،;؛:])\s+")

_FENCE = re.compile(r"^\s*(?:```|~~~).*$")
_RULE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_TABLE_RULE = re.compile(r"^[\s|:-]*-{2,}[\s|:-]*$")
_LEAD = re.compile(r"^\s*(?:>\s?)*(?:#{1,6}\s+|[-*+•‣▪◦●–]\s+)?")
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_ADDRESS = re.compile(
    r"<?\bhttps?://(?:www\.)?([^\s/<>)\]]*[^\s/<>)\].,;:!?؟،])(?:/[^\s<>)\]]*)?>?"
)
_TAG = re.compile(r"</?(?:br|p|b|i|u|em|strong|span|div|sup|sub|ul|ol|li|code)\b[^>]*>", re.I)
_BOLD = re.compile(r"(\*{2,3}|__)(?=\S)(.+?)(?<=\S)\1")
_ITALIC = re.compile(r"(?<![\w*])\*(?=[^\s*])([^*]+?)(?<=[^\s*])\*(?![\w*])")
_ITALIC_LINE = re.compile(r"(?<!\w)_(?=[^\s_])([^_]+?)(?<=[^\s_])_(?!\w)")
_STRUCK = re.compile(r"~~(.+?)~~")


@dataclass(frozen=True)
class Piece:
    language: str
    # Whose voice reads it. A mixed text has a voice too.
    voice: str
    words: str


def without_markup(text: str) -> str:
    lines = []
    for line in text.splitlines():
        if _FENCE.match(line) or _RULE.match(line) or _TABLE_RULE.match(line):
            continue
        line = _LEAD.sub("", line).strip()
        if line.startswith("|") and line.endswith("|"):
            line = ", ".join(cell.strip() for cell in line.strip("|").split("|") if cell.strip())
        line = _ADDRESS.sub(r"\1", _LINK.sub(r"\1", line))
        line = _TAG.sub(" ", line)
        for _ in range(2):  # Bold within italic, or the other way round.
            line = _ITALIC_LINE.sub(r"\1", _ITALIC.sub(r"\1", _BOLD.sub(r"\2", line)))
        line = _STRUCK.sub(r"\1", line).replace("**", "").replace("`", "")
        lines.append(re.sub(r"\s+", " ", line).strip())
    return "\n".join(line for line in lines if line)


def _language(sentence: str) -> str | None:
    """By script. None: no letters."""
    letters = len(_LETTER.findall(sentence))
    if not letters:
        return None
    if len(_LATIN.findall(sentence)) * 2 > letters:
        return ENGLISH
    if len(_ARABIC.findall(sentence)) * 2 > letters and not _NOT_ARABIC.search(sentence):
        return ARABIC
    return MIXED


def _voice(sentence: str, language: str) -> str:
    if language != MIXED:
        return language
    arabic = len(_ARABIC.findall(sentence)) > len(_LATIN.findall(sentence))
    return ARABIC if arabic else ENGLISH


def _parts(words: str) -> list[str]:
    if len(words) <= MAX_PIECE_CHARS:
        return [words]
    parts: list[str] = []
    for clause in _CLAUSE.split(words):
        short = parts and min(len(parts[-1]), len(clause)) < MIN_PIECE_CHARS
        if parts and (short or len(parts[-1]) + 1 + len(clause) <= MAX_PIECE_CHARS):
            parts[-1] += f" {clause}"
        else:
            parts.append(clause)
    return [
        part
        for long in parts
        for part in textwrap.wrap(
            long, MODEL_LIMIT_CHARS, break_long_words=False, break_on_hyphens=False
        )
    ]


def pieces(text: str) -> list[Piece]:
    """In order. Empty when there is nothing to say."""
    sentences = [s for s in split(without_markup(text)) if any(c.isalnum() for c in s)]
    languages = [_language(s) for s in sentences]
    # A sentence of figures only is read in the language of the one before it, or else of the next.
    current = next((found for found in languages if found), ENGLISH)
    result = []
    for sentence, found in zip(sentences, languages, strict=True):
        current = found or current
        voice = _voice(sentence, current)
        words = speak_numbers(sentence, current)
        result += [Piece(current, voice, part) for part in _parts(words)]
    return result
