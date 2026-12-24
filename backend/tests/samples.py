"""Good and hostile files, built while the tests run. Nothing here is a real document."""

import io
import re
import zipfile
from pathlib import Path

import pypdfium2

CONTENT_TYPES = (
    b'<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/'
    b'content-types"><Default Extension="xml" ContentType="application/xml"/></Types>'
)
DOCUMENT = (
    '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/'
    'wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>مرحبا hello</w:t></w:r></w:p></w:body>'
    "</w:document>"
).encode()


def pdf(pages: int = 1, width: float = 595, height: float = 842) -> bytes:
    document = pypdfium2.PdfDocument.new()
    for _ in range(pages):
        document.new_page(width, height).close()
    target = io.BytesIO()
    document.save(target)
    document.close()
    return target.getvalue()


def scan_pdf(
    pages: int = 1, text_pages: dict[int, str | list[str]] | None = None, seed: int = 0
) -> bytes:
    """Pages that hold only a picture, like a scan: no text to extract. Each page's picture is
    different, so each renders differently. `text_pages` adds good text pages at those numbers
    instead: one line of text, or a list of lines for a fuller page. `seed` changes every
    picture, for a file with another hash."""
    text_pages = text_pages or {}
    if text_pages:
        # Text pages come from text_pdf, the pictures are added to its other pages.
        layout = [
            _text_lines(text_pages[n]) if n in text_pages else [] for n in range(1, pages + 1)
        ]
        document = pypdfium2.PdfDocument(text_pdf(layout))
    else:
        document = pypdfium2.PdfDocument.new()
        for _ in range(pages):
            document.new_page(595, 842).close()
    for index in range(pages):
        if index + 1 in text_pages:
            continue
        page = document[index]
        bitmap = pypdfium2.PdfBitmap.new_native(300, 200, pypdfium2.raw.FPDFBitmap_BGR)
        bitmap.fill_rect((255, 255, 255, 255), 0, 0, 300, 200)
        bitmap.fill_rect((0, 0, 0, 255), 10 + 7 * index + seed, 20, 120, 12)
        image = pypdfium2.PdfImage.new(document)
        image.set_bitmap(bitmap)
        image.set_matrix(pypdfium2.PdfMatrix().scale(450, 300).translate(72, 400))
        page.insert_obj(image)
        page.gen_content()
        page.close()
    target = io.BytesIO()
    document.save(target)
    document.close()
    return target.getvalue()


def _text_lines(text: str | list[str]) -> list[tuple[float, float, str]]:
    if isinstance(text, str):
        return [(72, 700, text)]
    return [(72, 780 - 18 * index, line) for index, line in enumerate(text)]


def text_pdf(
    pages: list[list[tuple[float, float, str]]],
    visual_arabic: bool = True,
    rules: list[tuple[float, float, float, float]] = [],  # noqa: B006 - never changed
) -> bytes:
    """Pages of (x, y, text), with the same drawn lines on each: from x, y to x, y. The font has
    no glyphs, only a map from codes to characters, which is all text extraction reads.

    Real PDFs store Arabic in visual order, right to left as drawn. `visual_arabic=False` stores
    it in reading order instead, which is what a broken PDF looks like when extracted.
    """

    def drawn(text: str) -> str:
        arabic = any("\u0600" <= c <= "\u06ff" or "\ufb50" <= c <= "\ufeff" for c in text)
        return text[::-1] if arabic and visual_arabic else text

    chars = sorted({c for page in pages for _, _, s in page for c in s})
    cid = {c: i + 1 for i, c in enumerate(chars)}
    pairs = "".join(f"<{cid[c]:04X}> <{ord(c):04X}>\n" for c in chars)
    cmap = (
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
        "/CMapName /Adobe-Identity-UCS def /CMapType 2 def\n"
        "1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
        f"{len(chars)} beginbfchar\n{pairs}endbfchar\n"
        "endcmap CMapName currentdict /CMap defineresource pop end end\n"
    ).encode()
    objects: list[bytes] = [b"", b""]

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    def stream(data: bytes) -> bytes:
        return b"<< /Length %d >>\nstream\n" % len(data) + data + b"\nendstream"

    to_unicode = add(stream(cmap))
    descriptor = add(
        b"<< /Type /FontDescriptor /FontName /Plain /Flags 4 /FontBBox [0 0 1000 1000]"
        b" /ItalicAngle 0 /Ascent 800 /Descent -200 /CapHeight 700 /StemV 80 >>"
    )
    descendant = add(
        b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /Plain /CIDSystemInfo"
        b" << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >>"
        b" /FontDescriptor %d 0 R /DW 500 >>" % descriptor
    )
    font = add(
        b"<< /Type /Font /Subtype /Type0 /BaseFont /Plain /Encoding /Identity-H"
        b" /DescendantFonts [%d 0 R] /ToUnicode %d 0 R >>" % (descendant, to_unicode)
    )
    kids = []
    for page in pages:
        operations = "\n".join(
            f"BT /F1 12 Tf {x} {y} Td <{''.join(f'{cid[c]:04X}' for c in drawn(s))}> Tj ET"
            for x, y, s in page
        )
        operations += "".join(f"\n{a} {b} m {c} {d} l S" for a, b, c, d in rules)
        content = add(stream(operations.encode()))
        kids.append(
            add(
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842]"
                b" /Resources << /Font << /F1 %d 0 R >> >> /Contents %d 0 R >>" % (font, content)
            )
        )
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (
        b" ".join(b"%d 0 R" % k for k in kids),
        len(kids),
    )
    out, offsets = bytearray(b"%PDF-1.7\n"), []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        start,
    )
    return bytes(out)


def word(body: str) -> bytes:
    """A DOCX whose document body is the given WordprocessingML."""
    document = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        ' xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">'
        f"<w:body>{body}</w:body></w:document>"
    )
    return docx(document=document.encode())


def encrypted_pdf() -> bytes:
    """Asks for a password nobody has: the stored password check is meaningless."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] >>",
        b"<< /Filter /Standard /V 1 /R 2 /P -4 /O <%s> /U <%s> >>" % (b"11" * 32, b"22" * 32),
    ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    start = len(out)
    out += b"xref\n0 5\n0000000000 65535 f \n"
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += (
        b"trailer\n<< /Size 5 /Root 1 0 R /Encrypt 4 0 R /ID [<%s> <%s>] >>\n" % ((b"33" * 16,) * 2)
        + b"startxref\n%d\n%%%%EOF\n" % start
    )
    return bytes(out)


def docx(extra: dict[str, bytes] | None = None, document: bytes = DOCUMENT) -> bytes:
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        parts = {"[Content_Types].xml": CONTENT_TYPES, "word/document.xml": document}
        for name, body in (parts | (extra or {})).items():
            archive.writestr(name, body)
    return target.getvalue()


def lying_docx() -> bytes:
    """Claims a part is tiny when it is not."""
    data = bytearray(docx({"word/big.xml": b"<a>" + b"x" * 5_000_000 + b"</a>"}))
    real = (5_000_007).to_bytes(4, "little")
    assert data.count(real) == 2
    return bytes(data.replace(real, (50).to_bytes(4, "little")))


def entity_bomb() -> bytes:
    levels = "".join(f'<!ENTITY e{n} "{"".join([f"&e{n - 1};"] * 10)}">' for n in range(1, 10))
    return f'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY e0 "ha">{levels}]><a>&e9;</a>'.encode()


XXE = b'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x SYSTEM "file:///etc/passwd">]><a>&x;</a>'
REMOTE_DTD = b'<?xml version="1.0"?><!DOCTYPE a SYSTEM "https://example.com/a.dtd"><a/>'

# name -> (kind, how to build it, expected error)
HOSTILE = {
    "pdf with other content": ("pdf", lambda: b"MZ" + b"\0" * 2000, "file_type_mismatch"),
    "pdf that is really a docx": ("pdf", docx, "file_type_mismatch"),
    "pdf cut off": ("pdf", lambda: b"%PDF-1.7\ngarbage", "file_damaged"),
    "pdf with a password": ("pdf", encrypted_pdf, "file_encrypted"),
    "pdf with 1001 pages": ("pdf", lambda: pdf(1001), "too_many_pages"),
    "pdf with a giant page": ("pdf", lambda: pdf(1, 50_000, 50_000), "page_too_large"),
    "docx that is really a pdf": ("docx", pdf, "file_type_mismatch"),
    "docx cut off": ("docx", lambda: docx()[:-40], "file_damaged"),
    "zip that is not a docx": (
        "docx",
        lambda: _zip({"readme.txt": b"hello"}),
        "file_type_mismatch",
    ),
    "docx zip bomb": ("docx", lambda: docx({"word/a.bin": b"\0" * 20_000_000}), "archive_unsafe"),
    "docx that expands too far": (
        "docx",
        lambda: docx({f"word/{n}.bin": (b"%d " % n * 8 + b"\0" * 100) * 400_000 for n in range(6)}),
        "archive_unsafe",
    ),
    "docx with 2001 entries": (
        "docx",
        lambda: docx({f"word/{n}.bin": b"" for n in range(1999)} | {"x": b"", "y": b""}),
        "archive_unsafe",
    ),
    "docx lying about sizes": ("docx", lying_docx, "file_damaged"),
    "docx escaping its folder": (
        "docx",
        lambda: docx({"../../evil.xml": b"<a/>"}),
        "archive_unsafe",
    ),
    "docx with an absolute path": ("docx", lambda: docx({"/etc/evil": b""}), "archive_unsafe"),
    "docx with a drive path": ("docx", lambda: docx({"C:/evil": b""}), "archive_unsafe"),
    "docx reading local files": ("docx", lambda: docx(document=XXE), "docx_unsafe_xml"),
    "docx with an entity bomb": ("docx", lambda: docx(document=entity_bomb()), "docx_unsafe_xml"),
    "docx loading a remote file": ("docx", lambda: docx(document=REMOTE_DTD), "docx_unsafe_xml"),
    "docx hiding entities in a side part": (
        "docx",
        lambda: docx({"word/_rels/document.xml.rels": XXE}),
        "docx_unsafe_xml",
    ),
    "docx with broken xml": ("docx", lambda: docx(document=b"<a><b></a>"), "file_damaged"),
    "docx with macros": ("docx", lambda: docx({"word/vbaProject.bin": b"x"}), "docx_macros"),
    "docx declared as macro-enabled": (
        "docx",
        lambda: docx(
            {"[Content_Types].xml": CONTENT_TYPES.replace(b"application/xml", b"x.macroEnabled")}
        ),
        "docx_macros",
    ),
    "text that is binary": ("txt", lambda: bytes(range(32)) * 10, "file_type_mismatch"),
    "text that is a pdf": ("txt", pdf, "file_type_mismatch"),
    "text that is a zip": ("md", docx, "file_type_mismatch"),
    "text in an unknown encoding": ("txt", lambda: "مرحبا".encode("cp1256"), "text_encoding"),
    "text cut inside a letter": ("txt", lambda: "مرحبا".encode()[:-1], "text_encoding"),
    "text with only spaces": ("md", lambda: b" \n\t ", "file_empty"),
}

# name -> (kind, how to build it, expected pages)
GOOD = {
    "pdf": ("pdf", lambda: pdf(3), 3),
    "pdf with exactly 1000 pages": ("pdf", lambda: pdf(1000), 1000),
    "docx": ("docx", docx, None),
    "arabic text": ("txt", lambda: "مرحبا بالعالم\r\n".encode(), None),
    "utf-8 with a marker": ("txt", lambda: "مرحبا".encode("utf-8-sig"), None),
    "utf-16 with a marker": ("txt", lambda: "مرحبا hello".encode("utf-16"), None),
    "markdown": ("md", lambda: b"# Title\n\n| a | b |\n", None),
}


SENTENCES = [
    "The clinic opens at 8.30 on weekdays and closes at 17.00.",
    "تفتح العيادة أبوابها في الساعة الثامنة صباحاً من الأحد إلى الخميس.",
    "Visitors should bring the referral letter and a valid identity card.",
    "يجب على المراجعين إحضار خطاب الإحالة وبطاقة الهوية السارية.",
    "Are results usually ready within three working days?",
    "هل يمكن تغيير الموعد عبر الهاتف؟ نعم، قبل يوم واحد على الأقل.",
]


def long_text(characters: int) -> str:
    """Made-up English and Arabic sentences, numbered so every passage differs."""
    parts, size, number = [], 0, 0
    while size < characters:
        number += 1
        sentence = f"{number}. {SENTENCES[number % len(SENTENCES)]}"
        sentence += "\n\n" if number % 5 == 0 else " "
        parts.append(sentence)
        size += len(sentence)
    return "".join(parts)


def _zip(parts: dict[str, bytes]) -> bytes:
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w") as archive:
        for name, body in parts.items():
            archive.writestr(name, body)
    return target.getvalue()


def says(text: str, hour: str) -> bool:
    """Whether an hour like 8:00 stands in the text by itself, and not within the clock time of a
    log line, like 18:00:12."""
    return re.search(rf"(?<![\d:]){re.escape(hour)}(?![\d:])", text) is not None


def write(folder: Path, content: bytes) -> Path:
    path = folder / "sample"
    path.write_bytes(content)
    return path
