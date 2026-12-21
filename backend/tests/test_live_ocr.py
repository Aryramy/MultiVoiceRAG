"""Real vision models reading synthetic Arabic scans. Runs only on request: it costs a little.

    $env:VR_LIVE_OCR = "1"
    .\\.venv\\Scripts\\python.exe -m pytest backend\\tests\\test_live_ocr.py -m live -s

It uses the keys already saved in this laptop's database, read in this process and never
printed, but runs the whole pipeline in a temporary database and data folder. Every page is
drawn here from made-up text, so no customer or private content reaches any provider. That is
also why the temporary workspace marks Gemini's paid tier as confirmed: free-tier content may
be used by Google, and this content is synthetic.

`VR_LIVE_OCR_MODELS` picks the models, as provider:model separated by commas.
"""

import ctypes
import io
import os
import re
import unicodedata
import uuid
from pathlib import Path

import pypdfium2
import pypdfium2.raw as pdfium_c
import pytest
from sqlalchemy import select

from app.core.config import OcrBackend, Settings
from app.core.crypto import build_box
from app.core.safe_http import SafeClient
from app.core.secrets_context import provider_key_context
from app.db.models import OcrSettings, ProviderKey, Workspace
from app.db.session import Database, Scope
from app.ingestion import ocr_plan
from app.ingestion.worker import build_worker
from tests.ingestion_support import job_and_version, new_workspace, queue_file
from tests.test_worker import run_all, stored

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not os.environ.get("VR_LIVE_OCR"), reason="set VR_LIVE_OCR=1 to run"),
]

DEFAULT_MODELS = (
    "gemini:gemini-3.5-flash,gemini:gemini-2.5-flash,"
    "openai:gpt-5.4-mini,openai:gpt-4.1-mini,"
    "openrouter:google/gemma-3-27b-it,openrouter:mistralai/mistral-small-3.2-24b-instruct,"
    "openrouter:meta-llama/llama-4-maverick"
)
FONTS = [Path(r"C:\Windows\Fonts\arial.ttf"), Path(r"C:\Windows\Fonts\tahoma.ttf")]

# Made up. Western and Arabic-Indic digits, as printed, must both come back as they are.
PARAGRAPH = [
    "مركز الأمل الطبي",
    "يفتح المركز أبوابه من الساعة 8 صباحا حتى 4 مساء.",
    "أيام العمل من الأحد إلى الخميس، والجمعة والسبت عطلة.",
    "للحجز اتصل على الرقم 920012345 أو زر مكتب الاستقبال.",
    "رسوم الكشف ١٥٠ ريالا وتشمل المتابعة لمدة ١٤ يوما.",
]
TABLE_TITLE = "جدول الأسعار"
# Cells in reading order: the first is the rightmost.
TABLE = [
    ["الخدمة", "السعر", "المدة"],
    ["كشف عام", "150", "20 دقيقة"],
    ["تحليل دم", "90", "10 دقائق"],
    ["أشعة سينية", "200", "15 دقيقة"],
    ["تخطيط القلب", "120", "30 دقيقة"],
]


# Drawing Arabic. pdfium places glyphs but does not join letters, so the text is shaped
# here into presentation forms and laid out right to left, as a printed page shows it.


def _forms() -> tuple[dict[str, dict[str, str]], dict[tuple[str, str], dict[str, str]]]:
    letters: dict[str, dict[str, str]] = {}
    ligatures: dict[tuple[str, str], dict[str, str]] = {}
    for code in range(0xFE70, 0xFEFD):
        form = chr(code)
        parts = unicodedata.decomposition(form).split()
        if len(parts) < 2 or not parts[0].startswith("<"):
            continue
        kind, base = parts[0].strip("<>"), [chr(int(p, 16)) for p in parts[1:]]
        if len(base) == 1:
            letters.setdefault(base[0], {})[kind] = form
        elif len(base) == 2 and base[0] == "\u0644":
            ligatures.setdefault((base[0], base[1]), {})[kind] = form
    return letters, ligatures


LETTERS, LAM_ALEF = _forms()


def _joins_forward(char: str) -> bool:
    return "initial" in LETTERS.get(char, {})


def _joins_back(char: str) -> bool:
    return "final" in LETTERS.get(char, {})


def shape(text: str) -> str:
    out, i = [], 0
    while i < len(text):
        char = text[i]
        before = i > 0 and _joins_forward(text[i - 1])
        nxt = text[i + 1] if i + 1 < len(text) else ""
        if (char, nxt) in LAM_ALEF:
            forms = LAM_ALEF[(char, nxt)]
            out.append(forms["final" if before and "final" in forms else "isolated"])
            i += 2
            continue
        forms = LETTERS.get(char)
        if not forms:
            out.append(char)
        else:
            after = _joins_forward(char) and _joins_back(nxt)
            kind = (
                "medial"
                if before and after and "medial" in forms
                else "final"
                if before and "final" in forms
                else "initial"
                if after
                else "isolated"
            )
            out.append(forms.get(kind, forms.get("isolated", char)))
        i += 1
    return "".join(out)


def visual(text: str) -> str:
    """Right to left as drawn, keeping runs of digits left to right."""
    runs = re.findall(r"[0-9\u0660-\u0669]+|[^0-9\u0660-\u0669]+", shape(text))
    return "".join(run if run[0].isdigit() else run[::-1] for run in reversed(runs))


class Page:
    def __init__(self, document: pypdfium2.PdfDocument, font) -> None:
        self.document, self.font = document, font
        self.page = document.new_page(595, 842)

    def text(self, words: str, right: float, top: float, size: float = 15) -> None:
        obj = pdfium_c.FPDFPageObj_CreateTextObj(self.document.raw, self.font, size)
        buffer = ctypes.create_string_buffer((visual(words) + "\0").encode("utf-16-le"))
        pdfium_c.FPDFText_SetText(obj, ctypes.cast(buffer, ctypes.POINTER(pdfium_c.FPDF_WCHAR)))
        left, bottom = ctypes.c_float(), ctypes.c_float()
        end, up = ctypes.c_float(), ctypes.c_float()
        pdfium_c.FPDFPageObj_GetBounds(obj, left, bottom, end, up)
        pdfium_c.FPDFPageObj_Transform(obj, 1, 0, 0, 1, right - end.value, top - size)
        pdfium_c.FPDFPage_InsertObject(self.page.raw, obj)

    def box(self, x: float, y: float, width: float, height: float) -> None:
        obj = pdfium_c.FPDFPageObj_CreateNewRect(x, y, width, height)
        pdfium_c.FPDFPageObj_SetStrokeColor(obj, 0, 0, 0, 255)
        pdfium_c.FPDFPageObj_SetStrokeWidth(obj, 1)
        pdfium_c.FPDFPath_SetDrawMode(obj, pdfium_c.FPDF_FILLMODE_NONE, True)
        pdfium_c.FPDFPage_InsertObject(self.page.raw, obj)


def arabic_scan() -> bytes:
    """Two scanned pages: a paragraph, then a ruled table. Pictures only, no text layer."""
    font_path = next(path for path in FONTS if path.exists())
    data = font_path.read_bytes()
    font_bytes = (ctypes.c_uint8 * len(data)).from_buffer_copy(data)
    drawn = pypdfium2.PdfDocument.new()
    font = pdfium_c.FPDFText_LoadFont(
        drawn.raw, font_bytes, len(data), pdfium_c.FPDF_FONT_TRUETYPE, True
    )
    first = Page(drawn, font)
    for number, line in enumerate(PARAGRAPH):
        first.text(line, 523, 760 - number * 34, 20 if number == 0 else 15)
    second = Page(drawn, font)
    second.text(TABLE_TITLE, 523, 760, 20)
    widths = [160, 110, 140]
    for row, cells in enumerate(TABLE):
        top, right = 700 - row * 36, 523
        for cell, width in zip(cells, widths, strict=True):
            second.box(right - width, top - 36, width, 36)
            second.text(cell, right - 10, top - 10)
            right -= width
    for page in (first, second):
        pdfium_c.FPDFPage_GenerateContent(page.page.raw)

    # Draw each page as a picture, slightly grey, and keep only the pictures.
    scan = pypdfium2.PdfDocument.new()
    for index in range(len(drawn)):
        bitmap = drawn[index].render(scale=150 / 72)
        page = scan.new_page(595, 842)
        image = pypdfium2.PdfImage.new(scan)
        image.set_bitmap(bitmap)
        image.set_matrix(pypdfium2.PdfMatrix().scale(595, 842))
        page.insert_obj(image)
        page.gen_content()
    target = io.BytesIO()
    scan.save(target)
    del font_bytes
    return target.getvalue()


# Scoring


def tidy(text: str) -> str:
    text = re.sub(r"[#*_`>]", " ", text)
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text)).strip()


def distance(a: str, b: str) -> int:
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        previous, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            previous, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, previous + (x != y))
    return row[-1]


def character_error_rate(expected: str, got: str) -> float:
    expected, got = tidy(expected), tidy(got)
    return distance(expected, got) / max(1, len(expected))


def table_rows(text: str) -> list[list[str]]:
    rows = []
    for line in text.splitlines():
        if "|" not in line:
            continue
        cells = [tidy(c) for c in line.strip().strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        rows.append(cells)
    return rows


def table_result(text: str) -> str:
    rows = table_rows(text)
    if rows == TABLE:
        return "exact"
    if rows == [row[::-1] for row in TABLE]:
        return "columns reversed"
    if rows and len(rows) == len(TABLE):
        right = sum(a == b for a, b in zip(rows, TABLE, strict=True))
        return f"{right}/{len(TABLE)} rows exact"
    return f"no table ({len(rows)} rows)"


# The run


async def saved_keys() -> dict[str, str]:
    """The keys saved on this laptop, by provider. Kept in memory only."""
    settings = Settings()
    database, box = Database(settings.database_url), build_box(settings)
    keys: dict[str, str] = {}
    try:
        async with database.session(Scope(operator=True)) as session:
            workspaces = (await session.scalars(select(Workspace.id))).all()
        for workspace_id in workspaces:
            async with database.session(Scope(workspace_id=workspace_id)) as session:
                for key in await session.scalars(select(ProviderKey)):
                    context = provider_key_context(workspace_id, key.id)
                    keys.setdefault(key.provider, box.decrypt(key.secret, context))
    finally:
        await database.close()
    return keys


def chosen_models() -> list[tuple[str, str]]:
    listed = os.environ.get("VR_LIVE_OCR_MODELS") or DEFAULT_MODELS
    return [tuple(item.split(":", 1)) for item in listed.split(",") if item]


async def read_with(ingestion, worker, api_key, provider, model, content) -> dict:
    workspace_id = await new_workspace(ingestion.database)
    async with ingestion.database.session(Scope(workspace_id)) as session:
        key_id = uuid.uuid4()
        session.add(
            ProviderKey(
                id=key_id,
                provider=provider,
                secret=ingestion.box.encrypt(api_key, provider_key_context(workspace_id, key_id)),
                key_version=ingestion.box.version,
                hint="",
                models=[{"id": model, "capabilities": ["llm", "vision"]}],
                voices=[],
            )
        )
        session.add(OcrSettings(provider=provider, model=model, paid_tier_confirmed=True))
        await session.commit()
    _, version_id = await queue_file(
        ingestion.database, ingestion.files, workspace_id, content, "pdf"
    )
    await run_all(ingestion, workspace_id)
    async with ingestion.database.session(Scope(workspace_id)) as session:
        _, version = await job_and_version(ingestion.database, workspace_id, version_id)
        estimate = await ocr_plan.estimate(session, version)
        await ocr_plan.approve(session, version_id, estimate.to_bill)
        await session.commit()
    while await worker.run_workspace(workspace_id):
        pass
    job, version = await job_and_version(ingestion.database, workspace_id, version_id)
    pages, _, _ = await stored(ingestion, workspace_id, version_id)
    texts = [page.text or "" for page in pages]
    return {
        "state": version.state,
        "error": job.error_code,
        "confidence": [page.ocr_result for page in pages],
        "paragraph_cer": character_error_rate("\n".join(PARAGRAPH), texts[0]),
        "table": table_result(texts[1]) if len(texts) > 1 else "missing",
        "texts": texts,
    }


async def test_vision_models_read_synthetic_arabic_scans(ingestion, db_kind):
    if db_kind != "sqlite":
        pytest.skip("live OCR runs once, on SQLite")
    keys = await saved_keys()
    content = arabic_scan()
    vision = ingestion.settings.model_copy(update={"ocr_backend": OcrBackend.VISION})
    http = SafeClient(vision.allow_private_endpoints)
    worker = build_worker(
        vision, ingestion.database, ingestion.files, ingestion.vectors, box=ingestion.box, http=http
    )
    results = {}
    for provider, model in chosen_models():
        if provider not in keys:
            results[(provider, model)] = {"state": "skipped", "error": "no saved key"}
            continue
        results[(provider, model)] = await read_with(
            ingestion, worker, keys[provider], provider, model, content
        )
    print("\nprovider | model | state | error | confidence | paragraph CER | table")
    for (provider, model), result in results.items():
        print(
            f"{provider} | {model} | {result['state']} | {result.get('error')} | "
            f"{result.get('confidence')} | {result.get('paragraph_cer', 0):.3f} | "
            f"{result.get('table')}"
        )
    if os.environ.get("VR_LIVE_OCR_SHOW"):
        for (provider, model), result in results.items():
            print(f"\n--- {provider}:{model}")
            for text in result.get("texts", []):
                print(text, "\n")
    assert any(r["state"] == "searchable" for r in results.values())
