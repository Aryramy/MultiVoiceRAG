"""Text comes out of every file type without neighbouring words being joined."""

import random

import pytest

from app.ingestion.inspect_file import MAX_PAGES, Rejected
from app.ingestion.parse_file import PAGE_CHARS, Paginator, extract, paginate
from app.ingestion.quality import Quality, assess
from tests import samples


def parse(tmp_path, kind: str, content: bytes, first: int = 1, last: int = MAX_PAGES):
    return extract(samples.write(tmp_path, content), kind, first, last)


def texts(items) -> list[str]:
    return [item["text"] for item in items]


# PDF


def test_pdf_keeps_words_apart_and_lines_separate(tmp_path):
    content = samples.text_pdf(
        [[(72, 700, "alpha"), (200, 700, "beta"), (72, 650, "gamma")], [(72, 700, "second")]]
    )
    total, items = parse(tmp_path, "pdf", content)
    assert total == 2
    assert texts(items) == ["alpha beta\ngamma", "second"]
    assert [item["images"] for item in items] == [False, False]


def test_pdf_arabic_comes_out_in_reading_order(tmp_path):
    content = samples.text_pdf([[(72, 700, "hello world"), (72, 680, "مرحبا بالعالم")]])
    _, items = parse(tmp_path, "pdf", content)
    assert texts(items) == ["hello world\nمرحبا بالعالم"]


def test_pdf_reports_only_the_pages_asked_for(tmp_path):
    content = samples.text_pdf([[(72, 700, f"page {n}")] for n in range(1, 6)])
    total, items = parse(tmp_path, "pdf", content, 2, 3)
    assert (total, texts(items)) == (5, ["page 2", "page 3"])
    total, items = parse(tmp_path, "pdf", content, 0, 0)
    assert (total, items) == (5, [])


def test_pdf_stored_in_reading_order_is_caught_as_reversed(tmp_path):
    """The failure the quality check exists for: extraction flips it."""
    line = "ذهب الطالب إلى المدرسة في الصباح الباكر مع صديقه"
    content = samples.text_pdf([[(72, 700, line)]], visual_arabic=False)
    _, items = parse(tmp_path, "pdf", content)
    assert texts(items) != [line]
    assert assess(items[0]["text"]) is Quality.REVERSED_ARABIC


def test_pdf_without_text_is_empty(tmp_path):
    _, items = parse(tmp_path, "pdf", samples.pdf(2))
    assert texts(items) == ["", ""]
    assert assess(items[0]["text"], items[0]["images"]) is Quality.BLANK


# DOCX


def run(text: str) -> str:
    return f"<w:r><w:t xml:space='preserve'>{text}</w:t></w:r>"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # Word splits one word into runs freely: they must join with no space.
        (f"<w:p>{run('Hel')}{run('lo')}{run(' world')}</w:p>", "Hello world\n"),
        (f"<w:p>{run('مرح')}{run('با')}</w:p>", "مرحبا\n"),
        (f"<w:p>{run('a')}<w:r><w:tab/></w:r>{run('b')}</w:p>", "a\tb\n"),
        (f"<w:p>{run('a')}<w:r><w:br/></w:r>{run('b')}</w:p>", "a\nb\n"),
        (f"<w:p>{run('one')}</w:p><w:p>{run('two')}</w:p>", "one\ntwo\n"),
        (
            "<w:tbl><w:tr>"
            f"<w:tc><w:p>{run('cell')}</w:p><w:p>{run('more')}</w:p></w:tc>"
            f"<w:tc><w:p>{run('next')}</w:p></w:tc>"
            f"</w:tr><w:tr><w:tc><w:p>{run('row')}</w:p></w:tc></w:tr></w:tbl>",
            "\n| cell more | next |\n| row |  |\n\n",
        ),
        # Field codes and deleted text are not part of what the reader sees.
        (
            f"<w:p><w:r><w:instrText>PAGE</w:instrText></w:r><w:r><w:delText>old</w:delText>"
            f"</w:r>{run('kept')}</w:p>",
            "kept\n",
        ),
        # Text boxes are stored twice for old readers; read them once.
        (
            f"<w:p><mc:AlternateContent><mc:Choice>{run('box')}</mc:Choice>"
            f"<mc:Fallback>{run('box')}</mc:Fallback></mc:AlternateContent></w:p>",
            "box\n",
        ),
    ],
)
def test_docx_separates_words_only_where_word_does(tmp_path, body, expected):
    total, items = parse(tmp_path, "docx", samples.word(body))
    assert (total, texts(items)) == (1, [expected])


def test_docx_is_still_checked_for_safety(tmp_path):
    with pytest.raises(Rejected, match="docx_unsafe_xml"):
        parse(tmp_path, "docx", samples.docx(document=samples.XXE))


# TXT and Markdown


@pytest.mark.parametrize(
    "content",
    [
        "مرحبا hello\r\nworld".encode(),
        "مرحبا hello\r\nworld".encode("utf-8-sig"),
        "مرحبا hello\r\nworld".encode("utf-16"),
    ],
)
def test_text_reads_utf8_and_marked_utf16(tmp_path, content):
    _, items = parse(tmp_path, "txt", content)
    assert texts(items) == ["مرحبا hello\nworld"]


def test_text_in_another_encoding_is_refused_not_guessed(tmp_path):
    with pytest.raises(Rejected, match="text_encoding"):
        parse(tmp_path, "txt", "مرحبا بالعالم".encode("cp1256"))


def test_markdown_is_kept_as_written(tmp_path):
    _, items = parse(tmp_path, "md", b"# Title\n\n| a | b |\n")
    assert texts(items) == ["# Title\n\n| a | b |\n"]


def test_long_text_is_cut_into_pages_at_breaks_and_loses_nothing(tmp_path):
    text = samples.long_text(30_000)
    total, items = parse(tmp_path, "txt", text.encode())
    assert total == len(items) > 5
    assert "".join(texts(items)) == text
    for page in texts(items)[:-1]:
        assert PAGE_CHARS // 2 <= len(page) <= PAGE_CHARS
        # Never inside a word.
        assert page[-1].isspace()


def test_pages_do_not_depend_on_how_the_text_arrives():
    text = samples.long_text(20_000)

    def cut(sizes: random.Random | None) -> list[str]:
        pages = Paginator(PAGE_CHARS, 1, 1000)
        position = 0
        while position < len(text):
            step = sizes.randint(1, 9000) if sizes else len(text)
            pages.feed(text[position : position + step])
            position += step
        pages.close()
        return texts(pages.items)

    whole = cut(None)
    for seed in range(5):
        assert cut(random.Random(seed)) == whole


def test_a_huge_text_still_has_at_most_the_page_limit():
    def produce(emit):
        for _ in range(1000):
            emit("word " * 2000)

    total, items = paginate(produce, 1, 1)
    assert total <= MAX_PAGES
    assert len(items) == 1
