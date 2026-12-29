"""A sentence that opens by naming its own document, checked without the opening (a proposal:
the app does not do this yet).

"According to the Travel Policy, X" says X, and that the Travel Policy says so. The second part is
proven by the citation when every cited passage is of that document, so only X is left to check,
exactly as today. Nothing is removed for another title, a title inside the sentence, or an opening
that is not on the list, so those are stopped as today.
"""

import re

import pytest

from app.ingestion.normalize import normalize
from tests.title_set import CLAIMS

EXTENSION = re.compile(r"\.(pdf|docx|txt|md)$", re.IGNORECASE)
BREAK = re.compile(r"[\W_]+")
# {t} is the title. Nothing else may stand between these words and it.
FROM = r"according to|as stated in|as set out in|based on|under|per|in"
OPENINGS = [
    rf"(?:{FROM}) (?:the )?{{t}}(?: document)? ?[,:]",
    r"(?:the )?{t}(?: document)? (?:says|states|specifies|explains|notes|provides)(?: that|:)",
    r"(?:وفقا ل|طبقا ل|بحسب|حسب|استنادا الى|بناء على|في) ?(?:مستند |وثيقة |المستند )?{t} ?[،,:]",
    r"(?:ينص|تنص|يذكر|تذكر|يوضح|توضح|يشير|تشير) (?:مستند |وثيقة )?{t} (?:على|الى)? ?(?:ان|انه)",
]


def _plain(text: str) -> tuple[str, list[int]]:
    """The text in lower case and normalised, and for each character its place in the text."""
    out, places = [], []
    for place, char in enumerate(text):
        for c in normalize(char).lower() if not char.isspace() else " ":
            out.append(c)
            places.append(place)
    return "".join(out), places


def without_opening(sentence: str, titles: set[str]) -> str:
    """`titles`: of the documents of all cited passages. More than one: nothing is removed."""
    if len(titles) != 1:
        return sentence
    words = [w for w in BREAK.split(normalize(EXTENSION.sub("", next(iter(titles)))).lower()) if w]
    if not words:
        return sentence
    title = r"[\"'“«]?" + r"[\W_]+".join(map(re.escape, words)) + r"(?:\.\w{2,4})?[\"'”»]?"
    plain, places = _plain(sentence)
    for opening in OPENINGS:
        if found := re.match(r"\s*" + opening.replace("{t}", title), plain):
            if found.end() >= len(plain):
                return sentence
            rest = sentence[places[found.end()] :].lstrip()
            return rest[:1].upper() + rest[1:] if len(rest.split()) > 1 else sentence
    return sentence


def test_the_sentences_that_name_their_document_become_the_plain_ones():
    plain = {c.text[:1].upper() + c.text[1:] for c in CLAIMS if c.form == "plain"}
    left = {}
    for c in CLAIMS:
        after = without_opening(c.text, {c.title})
        if c.form in ("according", "says") and c.mistake != "name":
            if after not in plain:
                left[c.id] = after
        else:
            assert after == c.text, c.id
    assert not left, (len(left), list(left.items())[:5])


TRAVEL = "Travel Policy"
FACT = "Receipts are due within 14 days."
ARABIC = "سياسة السفر"
ARABIC_FACT = "تقدم الإيصالات خلال 14 يوما."


@pytest.mark.parametrize(
    ("sentence", "title", "expected"),
    [
        ("As stated in the Travel Policy, receipts are due within 14 days.", TRAVEL, FACT),
        ("Under the “Travel Policy”, receipts are due within 14 days.", TRAVEL, FACT),
        ("Based on the Travel Policy document, receipts are due within 14 days.", TRAVEL, FACT),
        ("The travel policy states: receipts are due within 14 days.", TRAVEL, FACT),
        (
            "According to Travel_Policy.pdf, receipts are due within 14 days.",
            "Travel_Policy.pdf",
            FACT,
        ),
        (
            "According to the Travel Policy, receipts are due within 14 days.",
            "travel-policy.docx",
            FACT,
        ),
        ("وفقًا لسياسة السفر، تقدم الإيصالات خلال 14 يوما.", ARABIC, ARABIC_FACT),
        ("بحسب «سياسة السفر»، تقدم الإيصالات خلال 14 يوما.", ARABIC, ARABIC_FACT),
        ("وفقاً لوثيقة سياسة السفر: تقدم الإيصالات خلال 14 يوما.", ARABIC, ARABIC_FACT),
        ("تنص سياسة السفر على أن تقدم الإيصالات خلال 14 يوما.", ARABIC, ARABIC_FACT),
    ],
)
def test_other_openings(sentence, title, expected):
    assert without_opening(sentence, {title}) == expected


@pytest.mark.parametrize(
    "sentence",
    [
        "The Travel Policy does not say that receipts are due within 14 days.",
        "The Travel Policy never states that receipts are due.",
        "Unlike the Travel Policy, the handbook allows it.",
        "According to the Travel Policy and the Staff Handbook, receipts are due.",
        "According to the Travel Policy 2024, receipts are due.",
        "According to the old Travel Policy, receipts are due.",
        "According to the Travel Policy manager, receipts are due.",
        "Receipts are due within 14 days, according to the Travel Policy.",
        "According to the Expense Policy, receipts are due within 14 days.",
        "According to the Travel Policy, no.",
        "According to the Travel Policy,",
        "لا تنص سياسة السفر على أن تقدم الإيصالات خلال 14 يوما.",
        "خلافا لسياسة السفر، لا تقدم الإيصالات.",
        "وفقا لسياسة السفر القديمة، تقدم الإيصالات.",
    ],
)
def test_nothing_else_is_removed(sentence):
    assert without_opening(sentence, {TRAVEL, *()}) == sentence
    assert without_opening(sentence, {ARABIC}) == sentence


def test_two_documents_cited_together():
    sentence = "According to the Travel Policy, receipts are due within 14 days."
    assert without_opening(sentence, {TRAVEL, "Staff Handbook"}) == sentence
