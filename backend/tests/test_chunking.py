"""Cutting pages at paragraphs, for each kind of file and in both languages."""

import pytest

from app.ingestion.chunking import MAX_CHARS, MIN_CHARS, is_heading, passages
from tests import passage_set

EN = "The tenant pays the rent on the first day of each month. Late payment costs QAR 50 a day."
AR = "يدفع المستأجر الإيجار في اليوم الأول من كل شهر. هل يجوز التأخير؟ لا يجوز ذلك دون موافقة."


def cut(text: str) -> list[str]:
    found = passages(text)
    assert [p.ordinal for p in found] == list(range(len(found)))
    assert all(0 < len(p.text) <= MAX_CHARS and p.text in text for p in found)
    # Every word is in a passage.
    assert {w for p in found for w in p.text.split()} >= {
        w for w in text.split() if len(w) <= MAX_CHARS
    }
    return [p.text for p in found]


def wrap(text: str, width: int = 80) -> str:
    """As a PDF gives it: a line break at every printed line and nothing between paragraphs."""
    lines = [""]
    for word in text.split():
        if len(lines[-1]) + len(word) >= width:
            lines.append("")
        lines[-1] = f"{lines[-1]} {word}".strip()
    return "\n".join(lines)


@pytest.mark.parametrize("body", [EN, AR])
def test_paragraphs_stay_whole(body):
    paragraphs = [" ".join([body] * n) for n in (3, 4, 2, 5, 3)]
    found = cut("\n\n".join(paragraphs))
    assert "\n\n".join(found) == "\n\n".join(paragraphs)


@pytest.mark.parametrize("doc", passage_set.DOCS)
def test_long_documents(doc):
    text = passage_set.text(doc)
    found = cut(text)
    # Nothing is repeated: every paragraph here fits in a passage.
    assert "".join("".join(found).split()) == "".join(text.split())
    assert not any(is_heading(p.split("\n\n")[-1]) for p in found)
    assert all(len(p) >= MIN_CHARS for p in found)


@pytest.mark.parametrize("body, title", [(EN, "RENT AND PAYMENT"), (AR, "## الإيجار والدفعات")])
def test_a_heading_starts_a_passage_and_stays_with_its_text(body, title):
    text = f"{body} {body}\n\n{title}\n\n{body} {body}"
    assert cut(text) == [f"{body} {body}", f"{title}\n\n{body} {body}"]


@pytest.mark.parametrize("body, title", [(EN, "RENT AND PAYMENT"), (AR, "الإيجار والدفعات")])
@pytest.mark.parametrize("gap", ["\n", "\n\n"])
def test_a_long_paragraph_is_cut_at_sentences_with_its_heading(body, title, gap):
    long = " ".join([body] * 20)
    found = cut(f"Before. {body} {body}{gap}{title}{gap}{long}{gap}After. {body} {body}")
    assert found[1].startswith(f"{title}{gap}{body[:20]}")
    assert found[0].startswith("Before.") and found[-1].startswith("After.")
    assert all(p.endswith((".", "؟")) for p in found)
    assert not any(p.strip() == title for p in found)


def test_a_heading_that_does_not_fit_with_its_paragraph_is_not_left_alone():
    sentences = " ".join([EN] * 7)
    assert len(sentences) <= MAX_CHARS < len(sentences) + 80
    found = cut(
        f"{'A long heading about the rent and its payment'.upper()}\n\n{sentences}" + "!" * 30
    )
    assert found[0].startswith("A LONG HEADING") and len(found[0]) > MIN_CHARS


@pytest.mark.parametrize("body", [EN, AR])
def test_a_heading_at_the_end_of_a_page_is_not_left_alone(body):
    """Its text is on the next page, and a passage never crosses a page."""
    short = f"{body} {body}"
    assert cut(f"{short}\n\nNOTICE PERIOD") == [f"{short}\n\nNOTICE PERIOD"]
    full = " ".join([body] * 20)
    last = cut(f"{full}\n\nNOTICE PERIOD")[-1]
    assert last.endswith("NOTICE PERIOD") and len(last) > len("NOTICE PERIOD") + 20


def test_short_sections_are_joined():
    text = "PARKING\n\nFree.\n\nPETS\n\nNot allowed.\n\nSMOKING\n\n" + EN + " " + EN
    assert cut(text) == [text]


@pytest.mark.parametrize("intro", ["Bring these papers:", "أحضر هذه الأوراق:"])
def test_a_list_stays_with_the_line_that_announces_it(intro):
    items = ["Passport copy", "Salary letter", "Bank statement"]
    text = "\n".join([f"{EN} {intro}", *items, "FEES", f"{EN} {EN}"])
    assert cut(text) == ["\n".join([f"{EN} {intro}", *items]), f"FEES\n{EN} {EN}"]


def test_a_long_list_is_cut_between_its_items():
    items = [
        f"- Item {n} is accepted in every branch and costs QAR {n}5.50 each" for n in range(30)
    ]
    found = cut("\n".join(["The price list:", *items]) + f"\n\n{EN}")
    assert len(found) > 2
    assert all(line in items for p in found[1:-1] for line in p.split("\n"))


@pytest.mark.parametrize("body", [EN, AR])
def test_word_files_have_a_paragraph_on_each_line(body):
    lines = [" ".join([body] * n) for n in (3, 3, 3, 3)]
    assert cut("\n".join(lines)) == ["\n".join(lines[:2]), "\n".join(lines[2:])]


@pytest.mark.parametrize("body, title", [(EN, "4. Notice period"), (AR, "٤. مدة الإشعار")])
def test_printed_lines_are_joined_into_paragraphs(body, title):
    """The paragraphs of a PDF come back, and its short lines are not taken for headings."""
    first, second, third = (" ".join([body] * n) + " Done now." for n in (4, 5, 5))
    page = "\n".join([wrap(first), wrap(second), title, wrap(third)])
    found = cut(page)
    assert all(p.endswith((".", "؟")) for p in found)
    assert [p for p in found if title in p] == [p for p in found if p.startswith(title)]
    assert len(found) == 3


@pytest.mark.parametrize("body", [EN, AR])
def test_a_pdf_page_without_any_structure_stays_within_the_limit(body):
    found = cut(wrap(" ".join([body] * 40)))
    assert all(p.endswith((".", "؟")) for p in found)
    assert min(map(len, found[:-1])) > 400
    # No sentence ends at all: cut at lines, then words, then anywhere.
    assert all(len(p) > 400 for p in cut(wrap("word " * 800))[:-1])
    assert "".join(cut("س" * 1500)) == "س" * 1500


def test_double_spaced_lines_are_joined_too():
    found = cut(wrap(" ".join([EN] * 30)).replace("\n", "\n\n"))
    assert min(map(len, found[:-1])) > 400


@pytest.mark.parametrize(
    "paragraph, expected",
    [
        ("## الإيجار والدفعات", True),
        ("الإيجار والدفعات", True),
        ("FUEL, OIL AND CLEANING", True),
        ("=======\n2. DEFINITIONS\n=======", True),
        ("Red diesel is not supplied.", False),
        ("The director must approve:", False),
        ("- Passport copy", False),
        ("هل يسمح بذلك؟", False),
        ("One line\nand another", False),
        ("====", False),
    ],
)
def test_headings(paragraph, expected):
    assert is_heading(paragraph) is expected
