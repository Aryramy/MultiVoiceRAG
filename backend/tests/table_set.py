"""One fully invented agreement in English and Arabic, with the layouts that broke tables (F032):
a contents page with dot leaders, a header and a footer on every page, and tables that continue on
the next page, with and without their column headers there, in both reading directions.

The rows below are the truth the tests compare with. `table_docs/agreement.docx` and `.pdf` are made
from them, and are the only documents of this kind in the repository:

    python -m tests.table_set        (needs LibreOffice; from backend/)
"""

import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from tests import samples

FOLDER = Path(__file__).parent / "table_docs"
DOCX, PDF = FOLDER / "agreement.docx", FOLDER / "agreement.pdf"


@dataclass(frozen=True)
class Table:
    section: str
    headers: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    widths: tuple[int, ...]
    rtl: bool = False
    # Whether Word repeats the column headers on each page.
    repeats: bool = False
    # Cells of the first column that hold the same text are one tall cell.
    merged: bool = False
    # A row above the column headers: its text and the columns it spans.
    above: tuple[tuple[str, int], ...] = ()
    ruled: bool = True
    # No row of column headers at all: a name and its value.
    plain: bool = False


def _days(n: int) -> str:
    return "1 working day" if n == 1 else f"{n} working days"


def _ar_days(n: int) -> str:
    if n == 1:
        return "يوم عمل واحد"
    return "يوما عمل" if n == 2 else f"{n} أيام عمل" if n <= 10 else f"{n} يوم عمل"


_EN = [
    ("Printing", "Poster printing", "Large sheets for the reading halls, in colour or in black."),
    ("Printing", "Leaflet printing", "Folded sheets for visitors. The text must be final."),
    ("Printing", "Badge printing", "Name badges for guests and for temporary staff."),
    ("Printing", "Label printing", "Shelf labels, with a code that the scanners can read."),
    ("Rooms", "Hall booking", "The large hall, with chairs, a stage and one technician."),
    ("Rooms", "Study room booking", "A quiet room for up to six members of one group."),
    ("Rooms", "Room set-up", "Tables and chairs are placed as shown in the plan sent with it."),
    ("Rooms", "Room cleaning", "Cleaning after an event, also of the kitchen and the corridor."),
    ("Repairs", "Book binding", "Loose pages are sewn again and the cover is replaced."),
    ("Repairs", "Map repair", "Torn maps are lined with thin paper and pressed flat."),
    ("Repairs", "Lamp repair", "Reading lamps, also the ones on the upper floor."),
    ("Repairs", "Scanner repair", "The scanners of the two lending desks and of the archive."),
    ("Archive", "Archive search", "A search by name, by year or by the number of the box."),
    ("Archive", "Archive copy", "Copies on paper or as a file. Old maps are only photographed."),
    ("Archive", "Archive visit", "A visit with a member of staff, for four people at most."),
    ("Archive", "Archive loan", "Only to other libraries, with a signed form and an insurance."),
    ("Digital", "Reader account", "A new account, or a changed name or address on an old one."),
    ("Digital", "Password reset", "Only at the desk, and only with a valid identity card."),
    ("Digital", "Catalogue change", "Wrong titles, authors and subjects in the public catalogue."),
    ("Digital", "Web page update", "Opening hours, news and the names of the persons in charge."),
    ("Courses", "Course for schools", "Two hours for one class, with a walk through the stores."),
    ("Courses", "Course for staff", "A half day on the lending system, for eight people at most."),
    ("Courses", "Course material", "Printed sheets for each person who takes part in a course."),
    ("Courses", "Course certificate", "Sent by post once the list of those present is complete."),
]
_AR = [
    ("الطباعة", "طباعة الملصقات", "أوراق كبيرة لقاعات القراءة، بالألوان أو بالأسود فقط."),
    ("الطباعة", "طباعة النشرات", "أوراق مطوية للزوار. يجب أن يكون النص نهائيا."),
    ("الطباعة", "طباعة البطاقات", "بطاقات بأسماء الضيوف والموظفين المؤقتين."),
    ("الطباعة", "طباعة ملصقات الرفوف", "ملصقات برمز QR تقرؤه أجهزة المسح في كل طابق."),
    ("القاعات", "حجز القاعة الكبرى", "القاعة مع الكراسي والمنصة وفني واحد طوال المدة."),
    ("القاعات", "حجز غرفة دراسة", "غرفة هادئة لمجموعة واحدة من 6 أعضاء على الأكثر."),
    ("القاعات", "تجهيز القاعة", "توضع الطاولات والكراسي حسب المخطط المرسل مع الطلب."),
    ("القاعات", "تنظيف القاعة", "التنظيف بعد الفعالية، ويشمل المطبخ والممر المجاور."),
    ("الإصلاح", "تجليد الكتب", "تخاط الصفحات المفكوكة من جديد ويستبدل الغلاف."),
    ("الإصلاح", "ترميم الخرائط", "تبطن الخرائط الممزقة بورق رقيق ثم تكبس حتى تستوي."),
    ("الإصلاح", "إصلاح المصابيح", "مصابيح القراءة، ومنها مصابيح الطابق العلوي."),
    ("الإصلاح", "إصلاح أجهزة المسح", "أجهزة Scan Pro 300 في مكتبي الإعارة وفي الأرشيف."),
    ("الأرشيف", "البحث في الأرشيف", "بحث بالاسم أو بالسنة أو برقم الصندوق المحفوظ."),
    ("الأرشيف", "نسخ من الأرشيف", "نسخ على الورق أو ملف PDF، أما الخرائط القديمة فتصور."),
    ("الأرشيف", "زيارة الأرشيف", "زيارة مع أحد الموظفين، لأربعة أشخاص على الأكثر."),
    ("الأرشيف", "إعارة من الأرشيف", "للمكتبات الأخرى فقط، مع نموذج موقع ووثيقة تأمين."),
    ("الخدمات الرقمية", "حساب قارئ", "حساب جديد، أو تغيير الاسم أو العنوان في حساب قديم."),
    ("الخدمات الرقمية", "تغيير كلمة المرور", "في المكتب فقط، وببطاقة هوية سارية المفعول."),
    ("الخدمات الرقمية", "تعديل الفهرس", "العناوين والمؤلفون والمواضيع الخاطئة في الفهرس."),
    ("الخدمات الرقمية", "تحديث صفحة الموقع", "ساعات العمل والأخبار وأسماء الأشخاص المسؤولين."),
]

SERVICES_EN = Table(
    "3.1 Services for departments",
    ("Group", "Service", "Description", "Time", "Fee"),
    tuple((g, s, d, _days(n + 2), f"QAR {30 + 7 * n}") for n, (g, s, d) in enumerate(_EN)),
    # So narrow that the time is broken inside a word.
    (1300, 1700, 3750, 950, 1300),
    merged=True,
)
SERVICES_AR = Table(
    "3.1 الخدمات المقدمة للإدارات",
    ("المجموعة", "الخدمة", "الوصف", "المدة", "الرسوم"),
    tuple((g, s, d, _ar_days(n + 1), f"{35 + 6 * n} ريالا") for n, (g, s, d) in enumerate(_AR)),
    (1400, 1700, 3200, 1400, 1300),
    rtl=True,
)
# Every page has its column headers, and the rows look alike apart from the numbers.
BRANCHES_EN = Table(
    "3.2 Branches and their desks",
    ("Branch", "Desk opens", "Desk closes", "Extension"),
    tuple(
        (
            f"{name} branch",
            f"{7 + n % 3}:{15 * (n % 4):02d}",
            f"{15 + n % 5}:30",
            str(4100 + 17 * n),
        )
        for n, name in enumerate(
            "Harbour Garden Museum Station Market Tower Bridge Lake Hill Forest Castle Mill River "
            "Beach North South East West Old New Upper Lower Inner Outer Middle Corner Park Field "
            "Orchard Valley Meadow Island Coast Desert Palm Pearl Dune Cedar Olive Maple".split()
        )
    ),
    (3000, 2000, 2000, 2000),
    repeats=True,
)
LEVELS_EN = Table(
    "3.3 Answers to complaints",
    ("Level", "First answer", "Final answer", "Handled by"),
    (
        ("Urgent", "2 hours", "1 working day", "Duty manager"),
        ("Normal", "6 hours", "4 working days", "Service desk"),
        ("Low", "3 working days", "12 working days", "Branch office"),
    ),
    (2000, 2300, 2300, 2400),
    above=(("Level", 1), ("Time limit", 2), ("Handled by", 1)),
)
LEVELS_AR = Table(
    "3.3 الرد على الشكاوى",
    ("المستوى", "الرد الأول", "الرد النهائي", "الجهة المسؤولة"),
    (
        ("عاجل", "ساعتان", "يوم عمل واحد", "المدير المناوب"),
        ("عادي", "6 ساعات", "4 أيام عمل", "مكتب الخدمة"),
        ("منخفض", "3 أيام عمل", "12 يوم عمل", "إدارة الفرع"),
    ),
    (2000, 2300, 2300, 2400),
    rtl=True,
    above=(("المستوى", 1), ("المهلة", 2), ("الجهة المسؤولة", 1)),
)
CONTACT_EN = Table(
    "4. Contact",
    (),
    (
        ("Service desk", "Extension 4001, ground floor"),
        ("Duty manager", "Extension 4090, at night as well"),
        ("Lost property", "Extension 4555, room B12"),
    ),
    (3000, 6000),
    plain=True,
)
CONTACT_AR = Table(
    "4. التواصل",
    (),
    (
        ("مكتب الخدمة", "التحويلة 4001، الطابق الأرضي"),
        ("المدير المناوب", "التحويلة 4090، في الليل أيضا"),
        ("المفقودات", "التحويلة 4555، الغرفة B12"),
    ),
    (3000, 6000),
    rtl=True,
    plain=True,
)
# Columns kept apart by space alone.
FINES_EN = Table(
    "5. Late returns",
    ("Item", "Free days", "Fine for each day"),
    (
        ("Novel", "3", "QAR 1"),
        ("Map", "0", "QAR 25"),
        ("Audio book", "2", "QAR 4"),
        ("Reference work", "1", "QAR 15"),
    ),
    (3000, 3000, 3000),
    ruled=False,
)
TABLES = (
    SERVICES_EN,
    BRANCHES_EN,
    LEVELS_EN,
    CONTACT_EN,
    FINES_EN,
    SERVICES_AR,
    LEVELS_AR,
    CONTACT_AR,
)

HEADER = "Lantern Library — Service Agreement"
FOOTER = ("Issued: March 2031", "Version 4.2", "For internal use – للاستخدام الداخلي")
CONTENTS_EN = ["1. Purpose", "2. Definitions", *(t.section for t in TABLES if not t.rtl)]
CONTENTS_AR = ["1. الغرض", "2. التعريفات", *(t.section for t in TABLES if t.rtl)]
PROSE_EN = (
    "The Lantern Library serves twelve departments. This agreement says what they can ask for, "
    "how long each request takes and who is responsible for it. All times are counted from the "
    "moment a complete request reaches the service desk. A request without a cost centre is sent "
    "back, and the time starts again when it returns."
)
PROSE_AR = (
    "تخدم مكتبة الفانوس اثنتي عشرة إدارة. تحدد هذه الاتفاقية ما يمكن طلبه ومدة كل طلب والجهة "
    "المسؤولة عنه. تحسب جميع المدد من لحظة وصول الطلب الكامل إلى مكتب الخدمة. يعاد كل طلب بلا "
    "مركز تكلفة، وتبدأ المدة من جديد عند عودته."
)


def _run(text: str, rtl: bool, style: str = "") -> str:
    direction = "<w:rtl/>" if rtl else ""
    return (
        f"<w:r><w:rPr>{style}{direction}</w:rPr>"
        f'<w:t xml:space="preserve">{escape(text)}</w:t></w:r>'
    )


def _paragraph(content: str, rtl: bool, extra: str = "") -> str:
    direction = "<w:bidi/>" if rtl else ""
    return f"<w:p><w:pPr>{extra}{direction}</w:pPr>{content}</w:p>"


BOLD = "<w:b/><w:bCs/>"


def _title(text: str, rtl: bool, size: int = 28, new_page: bool = False) -> str:
    style = f'{BOLD}<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>'
    start = "<w:pageBreakBefore/>" if new_page else ""
    return _paragraph(
        _run(text, rtl, style), rtl, f'<w:keepNext/>{start}<w:spacing w:before="240"/>'
    )


def _contents(title: str, lines: list[str], rtl: bool) -> str:
    tabs = '<w:tabs><w:tab w:val="right" w:leader="dot" w:pos="9000"/></w:tabs>'
    entries = [
        _paragraph(f"{_run(line, rtl)}<w:r><w:tab/></w:r>{_run(str(3 + n // 2), rtl)}", rtl, tabs)
        for n, line in enumerate(lines)
    ]
    return _title(title, rtl, new_page=True) + "".join(entries)


def _cell(text: str, width: int, rtl: bool, style: str = "", properties: str = "") -> str:
    return (
        f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>{properties}</w:tcPr>'
        f"{_paragraph(_run(text, rtl, style), rtl, SPACED)}</w:tc>"
    )


SPACED = '<w:spacing w:before="60" w:after="60" w:line="340" w:lineRule="auto"/>'
HEAD_FILL = '<w:shd w:val="clear" w:color="auto" w:fill="1F4E79"/>'
HEAD_STYLE = f'{BOLD}<w:color w:val="FFFFFF"/>'


def _table(table: Table) -> str:
    border = "single" if table.ruled else "none"
    sides = ("top", "left", "bottom", "right", "insideH", "insideV")
    borders = "".join(f'<w:{s} w:val="{border}" w:sz="4" w:color="7F9FBF"/>' for s in sides)
    out = [
        f"<w:tbl><w:tblPr>{'<w:bidiVisual/>' if table.rtl else ''}"
        f'<w:tblW w:w="{sum(table.widths)}" w:type="dxa"/><w:tblBorders>{borders}</w:tblBorders>'
        '<w:tblLayout w:type="fixed"/></w:tblPr><w:tblGrid>',
        *(f'<w:gridCol w:w="{w}"/>' for w in table.widths),
        "</w:tblGrid>",
    ]
    fill = HEAD_FILL if table.ruled else ""
    style = HEAD_STYLE if table.ruled else BOLD
    if table.above:
        cells, at = "", 0
        for text, span in table.above:
            tall = "" if span > 1 else '<w:vMerge w:val="restart"/>'
            wide = f'<w:gridSpan w:val="{span}"/>' if span > 1 else ""
            width = sum(table.widths[at : at + span])
            cells += _cell(text, width, table.rtl, style, wide + tall + fill)
            at += span
        out.append(f"<w:tr>{cells}</w:tr>")
    if table.headers:
        singles = {text for text, span in table.above if span == 1}
        cells = "".join(
            _cell("", w, table.rtl, style, "<w:vMerge/>" + fill)
            if h in singles
            else _cell(h, w, table.rtl, style, fill)
            for h, w in zip(table.headers, table.widths, strict=True)
        )
        again = "<w:trPr><w:tblHeader/></w:trPr>" if table.repeats else ""
        out.append(f"<w:tr>{again}{cells}</w:tr>")
    before = None
    for row in table.rows:
        cells = ""
        for n, (text, width) in enumerate(zip(row, table.widths, strict=True)):
            merge = ""
            if table.merged and n == 0:
                merge = "<w:vMerge/>" if text == before else '<w:vMerge w:val="restart"/>'
                text = "" if text == before else text
            cells += _cell(text, width, table.rtl, "", merge)
        before = row[0]
        out.append(f"<w:tr>{cells}</w:tr>")
    return "".join(out) + "</w:tbl>"


def _part(rtl: bool) -> str:
    prose = PROSE_AR if rtl else PROSE_EN
    names = ("اتفاقية الخدمة", "المحتويات") if rtl else ("Service Agreement", "Contents")
    lines = CONTENTS_AR if rtl else CONTENTS_EN
    out = [
        _title(names[0], rtl, 44, new_page=rtl),
        _paragraph(_run(prose, rtl), rtl),
        _contents(names[1], lines, rtl),
    ]
    for n, line in enumerate(lines[:2]):
        out += [_title(line, rtl, new_page=n == 0), _paragraph(_run(prose, rtl), rtl)]
    for table in TABLES:
        if table.rtl == rtl:
            out += [_title(table.section, rtl), _table(table), _paragraph(_run(prose, rtl), rtl)]
    return "".join(out)


def docx(header: str = HEADER, body: str = "") -> bytes:
    """The agreement below, or another document with the same styles, page and footer."""
    field = '<w:fldSimple w:instr=" PAGE "><w:r><w:t>1</w:t></w:r></w:fldSimple>'
    page = f"<w:p><w:r><w:t xml:space='preserve'>Page </w:t></w:r>{field}</w:p>"
    borders = "".join(
        f'<w:{s} w:val="single" w:sz="4"/>' for s in ("top", "left", "bottom", "right", "insideV")
    )
    cells = f'<w:tc><w:tcPr><w:tcW w:w="1600" w:type="dxa"/></w:tcPr>{page}</w:tc>' + "".join(
        _cell(text, 2450, False) for text in FOOTER
    )
    footer = (
        f"<w:tbl><w:tblPr><w:tblBorders>{borders}</w:tblBorders></w:tblPr>"
        f"<w:tr>{cells}</w:tr></w:tbl><w:p/>"
    )
    word = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    section = (
        f'<w:sectPr xmlns:r="{office}"><w:headerReference w:type="default" r:id="rId1"/>'
        '<w:footerReference w:type="default" r:id="rId2"/><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1300" w:right="1400" w:bottom="1300" w:left="1400" w:header="600"'
        ' w:footer="500" w:gutter="0"/></w:sectPr>'
    )
    defaults = (
        f'<w:styles {word}><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="DejaVu Sans"'
        ' w:hAnsi="DejaVu Sans" w:cs="DejaVu Sans"/><w:sz w:val="19"/><w:szCs w:val="19"/></w:rPr>'
        "</w:rPrDefault></w:docDefaults></w:styles>"
    )
    kind = "application/vnd.openxmlformats-officedocument.wordprocessingml"
    parts = {
        "[Content_Types].xml": (
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels"'
            ' ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            f'<Override PartName="/word/document.xml" ContentType="{kind}.document.main+xml"/>'
            f'<Override PartName="/word/styles.xml" ContentType="{kind}.styles+xml"/>'
            f'<Override PartName="/word/header1.xml" ContentType="{kind}.header+xml"/>'
            f'<Override PartName="/word/footer1.xml" ContentType="{kind}.footer+xml"/></Types>'
        ),
        "_rels/.rels": (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{office}/officeDocument" Target="word/document.xml"/>'
            "</Relationships>"
        ),
        "word/_rels/document.xml.rels": (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{office}/header" Target="header1.xml"/>'
            f'<Relationship Id="rId2" Type="{office}/footer" Target="footer1.xml"/>'
            f'<Relationship Id="rId3" Type="{office}/styles" Target="styles.xml"/></Relationships>'
        ),
        "word/styles.xml": defaults,
        "word/header1.xml": f"<w:hdr {word}>{_paragraph(_run(header, False), False)}</w:hdr>",
        "word/footer1.xml": f"<w:ftr {word}>{footer}</w:ftr>",
        "word/document.xml": (
            f"<w:document {word}><w:body>{body or _part(False) + _part(True)}{section}"
            "</w:body></w:document>"
        ),
    }
    return samples._zip({name: body.encode() for name, body in parts.items()})


def main() -> None:
    FOLDER.mkdir(exist_ok=True)
    DOCX.write_bytes(docx())
    with tempfile.TemporaryDirectory() as profile:
        subprocess.run(  # noqa: S603
            [  # noqa: S607
                "soffice",
                f"-env:UserInstallation=file://{profile}",
                "--headless",
                "--convert-to",
                "pdf",
                "--outdir",
                str(FOLDER),
                str(DOCX),
            ],
            check=True,
            timeout=120,
        )


if __name__ == "__main__":
    main()
