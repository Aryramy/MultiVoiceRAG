"""Good and hostile files, built while the tests run. Nothing here is a real document."""

import io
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


def _zip(parts: dict[str, bytes]) -> bytes:
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w") as archive:
        for name, body in parts.items():
            archive.writestr(name, body)
    return target.getvalue()


def write(folder: Path, content: bytes) -> Path:
    path = folder / "sample"
    path.write_bytes(content)
    return path
