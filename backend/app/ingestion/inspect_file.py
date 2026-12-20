"""Decides whether an uploaded file is safe to process. Runs only inside the sandbox:

python -m app.ingestion.inspect_file PATH KIND MEMORY_MB SECONDS

Prints {"pages": number or null} or {"error": code}. It reads and never extracts to disk.
"""

import codecs
import json
import re
import sys
import zipfile
import zlib
from pathlib import Path
from xml.sax import SAXParseException
from xml.sax.handler import ContentHandler

import defusedxml.sax
import pypdfium2
import pypdfium2.raw as pdfium
from defusedxml.common import DefusedXmlException

from app.ingestion.sandbox import limit_self

MAX_PAGES = 1000
# 200 inches, the largest page the PDF format is meant to have.
MAX_PAGE_POINTS = 14_400
MAX_ENTRIES = 2000
MAX_EXPANDED = 300 * 1024 * 1024
MAX_RATIO = 100
# Tiny parts may compress very well without being a threat.
RATIO_APPLIES_FROM = 1024 * 1024
CONTROL = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f]")


class Rejected(Exception):
    pass


def _start(path: Path, size: int) -> bytes:
    with path.open("rb") as file:
        return file.read(size)


def check_pdf(path: Path) -> int:
    if b"%PDF-" not in _start(path, 1024):
        raise Rejected("file_type_mismatch")
    try:
        document = pypdfium2.PdfDocument(path)
    except pypdfium2.PdfiumError:
        locked = pdfium.FPDF_GetLastError() == pdfium.FPDF_ERR_PASSWORD
        raise Rejected("file_encrypted" if locked else "file_damaged") from None
    try:
        if pdfium.FPDF_GetSecurityHandlerRevision(document) != -1:
            raise Rejected("file_encrypted")
        pages = len(document)
        if pages < 1:
            raise Rejected("file_damaged")
        if pages > MAX_PAGES:
            raise Rejected("too_many_pages")
        for number in range(pages):
            try:
                width, height = document.get_page_size(number)
            except pypdfium2.PdfiumError:
                raise Rejected("file_damaged") from None
            if not (0 < width <= MAX_PAGE_POINTS and 0 < height <= MAX_PAGE_POINTS):
                raise Rejected("page_too_large")
        return pages
    finally:
        document.close()


def check_docx(path: Path) -> None:
    if not _start(path, 4).startswith(b"PK\x03\x04"):
        raise Rejected("file_type_mismatch")
    try:
        with zipfile.ZipFile(path) as archive:
            _check_archive(archive)
            for entry in archive.infolist():
                if entry.filename.lower().endswith((".xml", ".rels")):
                    with archive.open(entry) as part:
                        defusedxml.sax.parse(part, ContentHandler(), forbid_dtd=True)
    except DefusedXmlException:
        raise Rejected("docx_unsafe_xml") from None
    except (zipfile.BadZipFile, NotImplementedError, EOFError, zlib.error, SAXParseException):
        raise Rejected("file_damaged") from None


def _check_archive(archive: zipfile.ZipFile) -> None:
    entries = archive.infolist()
    if len(entries) > MAX_ENTRIES:
        raise Rejected("archive_unsafe")
    if sum(e.file_size for e in entries) > MAX_EXPANDED:
        raise Rejected("archive_unsafe")
    names = {e.filename for e in entries}
    if len(names) != len(entries):
        raise Rejected("archive_unsafe")
    for entry in entries:
        name = entry.filename
        if entry.flag_bits & 0x1:
            raise Rejected("file_encrypted")
        if (
            name.startswith("/")
            or "\\" in name
            or ":" in name
            or ".." in name.split("/")
            or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
        ):
            raise Rejected("archive_unsafe")
        if (
            entry.file_size >= RATIO_APPLIES_FROM
            and entry.file_size > max(entry.compress_size, 1) * MAX_RATIO
        ):
            raise Rejected("archive_unsafe")
    if not {"[Content_Types].xml", "word/document.xml"} <= names:
        raise Rejected("file_type_mismatch")
    if any(name.lower().endswith("vbaproject.bin") for name in names):
        raise Rejected("docx_macros")
    # Content types are short; the size is already known to be sane.
    if b"macroenabled" in archive.read("[Content_Types].xml").lower():
        raise Rejected("docx_macros")


def check_text(path: Path) -> None:
    start = _start(path, 8)
    if start.startswith((b"%PDF-", b"PK\x03\x04", b"\xd0\xcf\x11\xe0")):
        raise Rejected("file_type_mismatch")
    utf16 = start.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    decoder = codecs.getincrementaldecoder("utf-16" if utf16 else "utf-8-sig")()
    has_text = False
    with path.open("rb") as file:
        while True:
            block = file.read(1024 * 1024)
            try:
                text = decoder.decode(block, final=not block)
            except UnicodeDecodeError:
                raise Rejected("text_encoding") from None
            if CONTROL.search(text):
                raise Rejected("file_type_mismatch")
            has_text = has_text or bool(text.strip())
            if not block:
                break
    if not has_text:
        raise Rejected("file_empty")


def main() -> None:
    path, kind, memory_mb, seconds = sys.argv[1:]
    limit_self(int(memory_mb), int(seconds))
    check = {"pdf": check_pdf, "docx": check_docx, "txt": check_text, "md": check_text}[kind]
    try:
        result = {"pages": check(Path(path))}
    except Rejected as error:
        result = {"error": str(error)}
    sys.stdout.write(json.dumps(result))


if __name__ == "__main__":
    main()
