"""Draws one PDF page as a greyscale PNG for OCR. Runs only inside the sandbox:

python -m app.ingestion.render_page PATH MEMORY_MB SECONDS PAGE

Prints the PNG, or {"error": code} as JSON. Up to 200 DPI and 2,000 pixels on the long side.
Changing either changes what a model sees, so also raise PROMPT_VERSION in app.adapters.ocr.

The PNG is written here with zlib, so no imaging library is needed.
"""

import json
import struct
import sys
import zlib
from pathlib import Path

import pypdfium2

from app.ingestion.sandbox import limit_self

DPI = 200
MAX_PIXELS = 2000
POINTS_PER_INCH = 72
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class RenderFailed(Exception):
    pass


def _chunk(kind: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + kind
        + data
        + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    )


def grey_png(width: int, height: int, stride: int, pixels: bytes) -> bytes:
    """An 8-bit greyscale PNG. Each row gets filter type 0 (none)."""
    rows = b"".join(b"\x00" + pixels[row * stride : row * stride + width] for row in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return (
        PNG_SIGNATURE
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(rows, 6))
        + _chunk(b"IEND", b"")
    )


def render(path: Path, number: int) -> bytes:
    try:
        document = pypdfium2.PdfDocument(path)
    except pypdfium2.PdfiumError:
        raise RenderFailed("file_damaged") from None
    try:
        if not 1 <= number <= len(document):
            raise RenderFailed("page_missing")
        page = document[number - 1]
        try:
            width, height = page.get_size()
            scale = min(DPI / POINTS_PER_INCH, MAX_PIXELS / max(width, height, 1))
            # Forms off: only what is printed on the page.
            bitmap = page.render(scale=scale, grayscale=True, may_draw_forms=False)
            try:
                if bitmap.n_channels != 1:
                    raise RenderFailed("render_failed")
                return grey_png(bitmap.width, bitmap.height, bitmap.stride, bytes(bitmap.buffer))
            finally:
                bitmap.close()
        finally:
            page.close()
    finally:
        document.close()


def main() -> None:
    path, memory_mb, seconds, number = sys.argv[1:]
    limit_self(int(memory_mb), int(seconds))
    try:
        sys.stdout.buffer.write(render(Path(path), int(number)))
    except RenderFailed as error:
        sys.stdout.write(json.dumps({"error": str(error)}))


if __name__ == "__main__":
    main()
