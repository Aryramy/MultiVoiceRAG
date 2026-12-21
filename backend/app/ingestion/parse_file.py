"""Extracts the text of some pages of a checked file. Runs only inside the sandbox:

python -m app.ingestion.parse_file PATH KIND MEMORY_MB SECONDS FIRST LAST

Prints {"pages": total, "items": [{"number", "text", "images"}]} for pages FIRST to LAST, or
{"error": code}. FIRST 0 returns only the total. Text stays exactly as extracted: judging and
normalising it happens later, in the worker.

PDF pages are real pages. DOCX, TXT and Markdown have none, so their text is cut into pages of
similar size at line or word breaks. The cut depends only on the text, so every call agrees.
"""

import json
import math
import sys
import zipfile
import zlib
from collections.abc import Callable
from pathlib import Path
from xml.sax import SAXParseException
from xml.sax.handler import ContentHandler, feature_namespaces

import defusedxml.sax
import pypdfium2
import pypdfium2.raw as pdfium
from defusedxml.common import DefusedXmlException

from app.ingestion.inspect_file import MAX_PAGES, Rejected, _check_archive
from app.ingestion.sandbox import limit_self

# Characters in a page cut from running text, unless the text needs more to stay within MAX_PAGES.
PAGE_CHARS = 4000
READ_CHARS = 64 * 1024
WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
COMPATIBILITY = "http://schemas.openxmlformats.org/markup-compatibility/2006"

Item = dict[str, object]


class Paginator:
    """Cuts running text into pages. Keeps only the pages asked for."""

    def __init__(self, page_chars: int, first: int, last: int) -> None:
        self.page_chars, self.first, self.last = page_chars, first, last
        self.buffer = ""
        self.count = 0
        self.items: list[Item] = []

    def feed(self, text: str) -> None:
        self.buffer += text
        # Strictly more than a page, so the cut never depends on how the text arrived.
        while len(self.buffer) > self.page_chars:
            cut = self._cut(self.buffer[: self.page_chars])
            self._page(self.buffer[:cut])
            self.buffer = self.buffer[cut:]

    def close(self) -> None:
        if self.buffer.strip() or self.count == 0:
            self._page(self.buffer)
        self.buffer = ""

    def _cut(self, window: str) -> int:
        """After the last line break in the second half, else the last space, else hard."""
        half = len(window) // 2
        for breaks in ("\n", " \t"):
            at = max(window.rfind(b, half) for b in breaks)
            if at >= half:
                return at + 1
        return len(window)

    def _page(self, text: str) -> None:
        self.count += 1
        if self.first <= self.count <= self.last:
            self.items.append({"number": self.count, "text": text, "images": False})


def paginate(produce: Callable[[Callable[[str], None]], None], first: int, last: int) -> tuple:
    """Two passes over the text: one to size the pages, one to cut them."""
    total = 0

    def count(text: str) -> None:
        nonlocal total
        total += len(text)

    produce(count)
    # Every page but the last is at least half full, so this keeps the count within MAX_PAGES.
    page_chars = max(PAGE_CHARS, math.ceil(2 * total / (MAX_PAGES - 1)))
    pages = Paginator(page_chars, first, last)
    produce(pages.feed)
    pages.close()
    return pages.count, pages.items


def text_producer(path: Path) -> Callable[[Callable[[str], None]], None]:
    """UTF-8, with or without a marker, or UTF-16 with a marker. Nothing else is guessed."""
    with path.open("rb") as file:
        start = file.read(4)
    utf16 = start.startswith((b"\xff\xfe", b"\xfe\xff"))
    encoding = "utf-16" if utf16 else "utf-8-sig"

    def produce(emit: Callable[[str], None]) -> None:
        try:
            with path.open(encoding=encoding, errors="strict", newline=None) as file:
                while block := file.read(READ_CHARS):
                    emit(block)
        except UnicodeDecodeError:
            raise Rejected("text_encoding") from None

    return produce


class DocxText(ContentHandler):
    """Runs join with no space, because Word splits words into runs freely. Tabs, breaks,
    paragraphs and table cells each get their own separator, so words never merge across them."""

    def __init__(self, emit: Callable[[str], None]) -> None:
        super().__init__()
        self.emit = emit
        self.in_text = False
        self.cells = 0
        # Alternate content repeats itself as a fallback for old readers; read it once.
        self.fallback = 0

    def startElementNS(self, name, qname, attrs) -> None:  # noqa: N802 - SAX interface
        uri, local = name
        if uri == COMPATIBILITY and local == "Fallback":
            self.fallback += 1
        if uri != WORD or self.fallback:
            return
        if local == "t":
            self.in_text = True
        elif local == "tab":
            self.emit("\t")
        elif local in ("br", "cr"):
            self.emit("\n")
        elif local == "noBreakHyphen":
            self.emit("-")
        elif local == "tc":
            self.cells += 1

    def endElementNS(self, name, qname) -> None:  # noqa: N802 - SAX interface
        uri, local = name
        if uri == COMPATIBILITY and local == "Fallback":
            self.fallback -= 1
        if uri != WORD or self.fallback:
            return
        if local == "t":
            self.in_text = False
        elif local == "p":
            # Paragraphs inside a cell stay on the cell's line.
            self.emit(" " if self.cells else "\n")
        elif local == "tc":
            self.cells -= 1
            self.emit("\t")
        elif local == "tr":
            self.emit("\n")

    def characters(self, content: str) -> None:
        if self.in_text and not self.fallback:
            self.emit(content)


def docx_producer(path: Path) -> Callable[[Callable[[str], None]], None]:
    def produce(emit: Callable[[str], None]) -> None:
        try:
            with zipfile.ZipFile(path) as archive:
                _check_archive(archive)
                with archive.open("word/document.xml") as part:
                    parser = defusedxml.sax.make_parser()
                    parser.forbid_dtd = True
                    parser.setFeature(feature_namespaces, True)
                    parser.setContentHandler(DocxText(emit))
                    parser.parse(part)
        except DefusedXmlException:
            raise Rejected("docx_unsafe_xml") from None
        except (zipfile.BadZipFile, NotImplementedError, EOFError, zlib.error, SAXParseException):
            raise Rejected("file_damaged") from None

    return produce


def pdf_pages(path: Path, first: int, last: int) -> tuple[int, list[Item]]:
    try:
        document = pypdfium2.PdfDocument(path)
    except pypdfium2.PdfiumError:
        raise Rejected("file_damaged") from None
    try:
        total = len(document)
        items = []
        for number in range(max(first, 1), min(last, total) + 1):
            page = document[number - 1]
            textpage = page.get_textpage()
            try:
                text = textpage.get_text_range().replace("\r\n", "\n").replace("\r", "\n")
                images = next(page.get_objects([pdfium.FPDF_PAGEOBJ_IMAGE]), None) is not None
            finally:
                textpage.close()
                page.close()
            items.append({"number": number, "text": text, "images": images})
        return total, items
    finally:
        document.close()


def extract(path: Path, kind: str, first: int, last: int) -> tuple[int, list[Item]]:
    """Total pages, and the pages from first to last. Raises Rejected."""
    if kind == "pdf":
        return pdf_pages(path, first, last)
    produce = docx_producer(path) if kind == "docx" else text_producer(path)
    return paginate(produce, first, last)


def main() -> None:
    path, kind, memory_mb, seconds, first, last = sys.argv[1:]
    limit_self(int(memory_mb), int(seconds))
    if kind not in ("pdf", "docx", "txt", "md"):
        raise SystemExit(2)
    try:
        total, items = extract(Path(path), kind, int(first), int(last))
        result: dict = {"pages": total, "items": items}
    except Rejected as error:
        result = {"error": str(error)}
    sys.stdout.write(json.dumps(result))


if __name__ == "__main__":
    main()
