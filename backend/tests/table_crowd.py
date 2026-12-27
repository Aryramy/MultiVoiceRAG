"""Twenty invented agreements that look alike, ten in English and ten in Arabic, to search among.

Each has two tables of the same form, as Word files:
- its own services. A name such as "flag repair" is in one agreement only, but others have
  "flag cleaning" and "sofa repair".
- shared services, the same ten in every agreement of its language, with other times and fees.
  Only the name of the library tells whose they are, and it is in the title of the document, in
  the page header and in the first paragraph, not in the rows.

No name is also in the agreement of tests/table_set.py. No language model wrote the values: they
are counted.
"""

from dataclasses import dataclass

from tests import table_set
from tests.table_set import Table

ROWS = 20

# English and Arabic name of each library. The first ten agreements are in English.
LIBRARIES = [
    ("Saffron", "الزعفران"), ("Juniper", "العرعر"), ("Granite", "الجرانيت"),
    ("Willow", "الصفصاف"), ("Copper", "النحاس"), ("Falcon", "الصقر"), ("Amber", "الكهرمان"),
    ("Jasmine", "الياسمين"), ("Silver", "الفضة"), ("Comet", "المذنب"), ("Marble", "الرخام"),
    ("Almond", "اللوز"), ("Thunder", "الرعد"), ("Indigo", "النيلة"), ("Gazelle", "الغزال"),
    ("Crystal", "البلور"), ("Mint", "النعناع"), ("Dolphin", "الدلفين"), ("Ruby", "الياقوت"),
    ("Compass", "البوصلة"),
]  # fmt: skip
THINGS = [
    ("Flag", "الأعلام"), ("Banner", "اللافتات"), ("Sofa", "الأرائك"), ("Drum", "الطبول"),
    ("Chair", "الكراسي"), ("Carpet", "السجاد"), ("Window", "النوافذ"), ("Door", "الأبواب"),
    ("Camera", "الكاميرات"), ("Printer", "الطابعات"), ("Screen", "الشاشات"),
    ("Radio", "أجهزة الراديو"), ("Curtain", "الستائر"), ("Shelf", "الرفوف"), ("Clock", "الساعات"),
    ("Ladder", "السلالم"), ("Mirror", "المرايا"), ("Bicycle", "الدراجات"), ("Piano", "البيانو"),
    ("Tent", "الخيام"), ("Kettle", "الغلايات"), ("Cabinet", "الخزائن"), ("Blanket", "البطانيات"),
    ("Helmet", "الخوذ"), ("Trolley", "العربات"),
]  # fmt: skip
ACTIONS = [
    ("repair", "إصلاح"), ("cleaning", "تنظيف"), ("rental", "تأجير"), ("storage", "تخزين"),
    ("delivery", "توصيل"), ("inspection", "فحص"), ("replacement", "استبدال"),
    ("labelling", "ترقيم"), ("collection", "جمع"), ("valuation", "تقييم"),
    ("recycling", "إعادة تدوير"), ("packing", "تغليف"), ("installation", "تركيب"),
    ("painting", "طلاء"), ("insurance", "تأمين"), ("purchase", "شراء"),
]  # fmt: skip
SHARED = [
    ("Parking permit", "تصريح مواقف السيارات"), ("Locker key", "مفتاح الخزانة الشخصية"),
    ("Visitor pass", "تصريح الزوار"), ("Bus transport", "النقل بالحافلة"),
    ("Catering order", "طلب الضيافة"), ("First aid course", "دورة الإسعافات الأولية"),
    ("Wi-Fi access", "الاتصال بشبكة Wi-Fi"), ("Text translation", "ترجمة النصوص"),
    ("Garden tour", "جولة الحديقة"), ("Lost card replacement", "بدل البطاقة المفقودة"),
]  # fmt: skip

HEADERS = (("Service", "Time", "Fee"), ("الخدمة", "المدة", "الرسوم"))
SECTIONS = (
    ("1. Purpose", "2. Services of this library", "3. General services"),
    ("1. الغرض", "2. خدمات هذه المكتبة", "3. الخدمات العامة"),
)
PROSE = (
    "The {} serves its members and the departments of the city. This agreement says what they "
    "can ask for and how long each request takes. Requests are made at the service desk or by "
    "telephone, and the time starts when the request is complete.",
    "تخدم {} أعضاءها وإدارات المدينة. تحدد هذه الاتفاقية ما يمكن طلبه ومدة كل طلب. تقدم "
    "الطلبات في مكتب الخدمة أو بالهاتف، وتبدأ المدة عند اكتمال الطلب.",
)


@dataclass(frozen=True)
class Agreement:
    arabic: bool
    # The library's name in the language of the agreement.
    library: str
    own: Table
    shared: Table
    # The names of its own services in the other language, in the order of the rows.
    other_names: tuple[str, ...]

    @property
    def title(self) -> str:
        return f"اتفاقية خدمات {self.library}" if self.arabic else f"{self.library} agreement"

    def docx(self) -> bytes:
        purpose = SECTIONS[self.arabic][0]
        prose = PROSE[self.arabic].format(self.library)
        body = [
            table_set._title(self.title, self.arabic, 44),
            table_set._title(purpose, self.arabic),
            table_set._paragraph(table_set._run(prose, self.arabic), self.arabic),
        ]
        for table in (self.own, self.shared):
            body += [table_set._title(table.section, self.arabic), table_set._table(table)]
        return table_set.docx(self.title, "".join(body))


def _name(pair: int, arabic: bool) -> str:
    """Every thing meets every action once: 400 names, no two alike."""
    thing, action = THINGS[pair % 25], ACTIONS[(pair // 25 + pair % 25) % 16]
    return f"{action[1]} {thing[1]}" if arabic else f"{thing[0]} {action[0]}"


def _row(name: str, n: int, arabic: bool) -> tuple[str, str, str]:
    days, fee = 2 + n * 7 % 29, 20 + n * 13 % 461
    if arabic:
        return name, table_set._ar_days(days), f"{fee} ريالا"
    return name, table_set._days(days), f"QAR {fee}"


def _agreement(n: int) -> Agreement:
    arabic = n >= 10
    own = [_name(n * ROWS + k, arabic) for k in range(ROWS)]
    shared = [names[arabic] for names in SHARED]
    english, name = LIBRARIES[n]
    sections, widths = SECTIONS[arabic], (4600, 2200, 2200)

    def table(section: str, services: list[str], first: int) -> Table:
        rows = tuple(_row(s, first + k, arabic) for k, s in enumerate(services))
        return Table(section, HEADERS[arabic], rows, widths, rtl=arabic, repeats=True)

    return Agreement(
        arabic,
        f"مكتبة {name}" if arabic else f"{english} Library",
        table(sections[1], own, n * ROWS),
        table(sections[2], shared, 1000 + n * 11),
        tuple(_name(n * ROWS + k, not arabic) for k in range(ROWS)),
    )


AGREEMENTS = [_agreement(n) for n in range(len(LIBRARIES))]
