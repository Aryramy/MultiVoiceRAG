"""Extracts the text of some pages of a checked file. Runs only inside the sandbox:

python -m app.ingestion.parse_file PATH KIND MEMORY_MB SECONDS FIRST LAST

Prints {"pages": total, "items": [{"number", "text", "images"}]} for pages FIRST to LAST, or
{"error": code}. FIRST 0 returns only the total. Items of a PDF also have "left_out" (headers,
footers and contents lines), or "layout_error" if only the plain text could be read. Tables are
written row by row (app.ingestion.tables). Other text stays as extracted: judging and normalising
it happens later, in the worker.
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
from defusedxml.common import DefusedXmlException

from app.ingestion import tables
from app.ingestion.chunking import MAX_HEADING, is_heading
from app.ingestion.inspect_file import MAX_PAGES, Rejected, _check_archive
from app.ingestion.pdf_layout import Reader, plain_page
from app.ingestion.sandbox import limit_self
from app.ingestion.tables import Look, Row

# Characters in a page cut from running text, unless the text needs more to stay within MAX_PAGES.
PAGE_CHARS = 4000
READ_CHARS = 64 * 1024
WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
COMPATIBILITY = "http://schemas.openxmlformats.org/markup-compatibility/2006"

MAX_SPAN = 100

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
        """After the last blank line in the second half, so between the parts of a table, else the
        last line break, else the last space, else hard."""
        half = len(window) // 2
        at = window.rfind("\n\n", half)
        if at >= half:
            return at + 2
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
    """Runs join with no space, because Word splits words into runs freely. Tabs, breaks and
    paragraphs each get their own separator, so words never merge across them. Tables are written
    row by row (app.ingestion.tables)."""

    def __init__(self, emit: Callable[[str], None]) -> None:
        super().__init__()
        self.emit = emit
        self.in_text = False
        # Alternate content repeats itself as a fallback for old readers; read it once.
        self.fallback = 0
        self.table: _WordTable | None = None
        # Tables within a cell of another table are text of that cell.
        self.depth = 0
        # A short paragraph waits: it may be the title of a table that follows.
        self.waiting: str | None = ""
        self.bold = self.all_bold = self.in_run = False
        self.section = ""

    def startElementNS(self, name, qname, attrs) -> None:  # noqa: N802 - SAX interface
        uri, local = name
        if uri == COMPATIBILITY and local == "Fallback":
            self.fallback += 1
        if uri != WORD or self.fallback:
            return
        value = attrs.get((WORD, "val"))
        table = self.table if self.depth == 1 else None
        if local == "t":
            self.in_text = True
        elif local == "tab" and self.in_run:
            self._write("\t")
        elif local in ("br", "cr"):
            self._write("\n")
        elif local == "noBreakHyphen":
            self._write("-")
        elif local == "p":
            self.all_bold = True
        elif local == "r":
            self.in_run, self.bold = True, False
            if table:
                table.colour = None
        elif local == "b":
            self.bold = value not in ("0", "false", "off")
        elif local == "tbl":
            self.depth += 1
            if self.depth == 1:
                self.table = _WordTable()
        elif table:
            table.start(local, value, attrs)

    def endElementNS(self, name, qname) -> None:  # noqa: N802 - SAX interface
        uri, local = name
        if uri == COMPATIBILITY and local == "Fallback":
            self.fallback -= 1
        if uri != WORD or self.fallback:
            return
        if local == "t":
            self.in_text = False
        elif local == "r":
            self.in_run = False
        elif local == "p":
            # Paragraphs inside a cell stay on the cell's line.
            if self.table:
                self._write(" ")
            else:
                self._end_paragraph()
        elif local == "tbl":
            self.depth -= 1
            if self.depth == 0 and self.table:
                self._end_table(self.table)
        elif self.table and self.depth == 1:
            self.table.end(local)

    def endDocument(self) -> None:  # noqa: N802 - SAX interface
        self._release()

    def characters(self, content: str) -> None:
        if self.in_text and not self.fallback:
            self._write(content)
            if content.strip():
                self.all_bold = self.all_bold and self.bold
                if self.table:
                    self.table.look(self.bold)

    def _write(self, text: str) -> None:
        if self.table:
            self.table.text.append(text)
        elif self.waiting is None:
            self.emit(text)
        else:
            if self.waiting.endswith("\n"):
                self._release()
            self.waiting += text
            if len(self.waiting) > 2 * MAX_HEADING:
                self._release()
                self.waiting = None

    def _release(self) -> None:
        if self.waiting:
            self.emit(self.waiting)
        self.waiting = ""

    def _end_paragraph(self) -> None:
        self._write("\n")
        line = (self.waiting or "").strip()
        if self.waiting is None:
            self.waiting = ""
        elif line and is_heading(line):
            self.section = line if self.all_bold else self.section
        elif line:
            self._release()

    def _end_table(self, table: "_WordTable") -> None:
        self.table = None
        rows = table.rows()
        title = (self.waiting or "").strip()
        if rows is None:
            self._release()
            self.emit("".join(f"{line}\n" for line in table.lines()))
            return
        if title and is_heading(title):
            self.waiting = ""
        else:
            self._release()
            title = self.section
        blocks = tables.write(*tables.split_head(rows, title))
        self.emit("".join(f"\n{block}\n" for block in blocks) + "\n")


class _WordTable:
    """The cells of a table as Word stores them: in reading order, also from right to left."""

    def __init__(self) -> None:
        self.found: list[tuple[list[tuple[str, int, str]], Look, bool]] = []
        self.text: list[str] = []
        self.colour: str | None = None
        self._new_row()
        self._new_cell()

    def _new_row(self) -> None:
        self.cells: list[tuple[str, int, str]] = []
        self.bold: list[bool] = []
        self.colours: set[str | None] = set()
        self.fills: set[str | None] = set()
        self.header = False

    def _new_cell(self) -> None:
        self.text, self.span, self.merge, self.fill = [], 1, "", None

    def start(self, local: str, value: str | None, attrs) -> None:
        if local == "tr":
            self._new_row()
        elif local == "tc":
            self._new_cell()
        elif local == "gridBefore" and value and value.isdecimal():
            self.cells += [("", 1, "")] * min(int(value), MAX_SPAN)
        elif local == "gridSpan" and value and value.isdecimal():
            self.span = min(max(int(value), 1), MAX_SPAN)
        elif local == "vMerge":
            self.merge = "start" if value == "restart" else "goes on"
        elif local == "tblHeader":
            self.header = value not in ("0", "false", "off")
        elif local == "color":
            self.colour = value
        elif local == "shd":
            fill = attrs.get((WORD, "fill"))
            self.fill = None if fill in (None, "auto", "FFFFFF", "ffffff") else fill

    def look(self, bold: bool) -> None:
        self.bold.append(bold)
        self.colours.add(self.colour)

    def end(self, local: str) -> None:
        if local == "tc":
            self.cells.append((tables.clean("".join(self.text)), self.span, self.merge))
            self.fills.add(self.fill)
            self._new_cell()
        elif local == "tr":
            look = Look(
                bool(self.bold) and all(self.bold), frozenset(self.colours), frozenset(self.fills)
            )
            self.found.append((self.cells, look, self.header))
            self._new_row()

    def rows(self) -> list[Row] | None:
        """None for a frame that only places things on the page."""
        width = max((sum(span for _, span, _ in cells) for cells, _, _ in self.found), default=0)
        filled = sum(bool(text) for cells, _, _ in self.found for text, _, _ in cells)
        if len(self.found) < 2 or width < 2 or filled < 3:
            return None
        rows: list[Row] = []
        for number, (cells, look, header) in enumerate(self.found):
            texts: list[str] = []
            places: list[object] = []
            for text, span, merge in cells:
                place: object = (number, len(texts))
                if merge == "goes on" and rows:
                    text, place = rows[-1].texts[len(texts)], rows[-1].cells[len(texts)]
                texts += [text] * span
                places += [place] * span
            missing = range(len(texts), width)
            rows.append(
                Row(
                    (*texts, *("" for _ in missing)),
                    (*places, *((number, n) for n in missing)),
                    look,
                    header,
                )
            )
        return rows

    def lines(self) -> list[str]:
        return ["\t".join(text for text, _, _ in cells) for cells, _, _ in self.found]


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
        reader = Reader(document)
        items: list[Item] = []
        for number in range(max(first, 1), min(last, reader.total) + 1):
            item: Item = {"number": number}
            try:
                item["text"], item["left_out"], item["images"] = reader.read(number)
            except Exception as error:  # noqa: BLE001 - one odd page must not cost the document
                item["text"], item["images"] = plain_page(document, number)
                item["layout_error"] = type(error).__name__
            items.append(item)
        total = reader.total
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
