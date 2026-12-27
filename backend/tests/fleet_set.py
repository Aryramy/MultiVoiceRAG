"""Sixteen invented maintenance plans that look alike, eight in English and eight in Arabic.

The second set for choosing how search finds the row of a table. The first one (tests/table_crowd)
showed the causes, so a way that fits it proves little. This one has another subject, other
columns and other forms of question. It was written before any ranking on it, and is not to be
changed to fit a result.

Each plan has ten tasks of its own ("brake check", while others have "brake test" and "horn
check") and eight that every plan of its language has, with other values. No language model wrote
the values: they are counted.
"""

from dataclasses import dataclass

from tests import table_set
from tests.table_set import Table

ROWS = 10
# English and Arabic name of each depot. The first eight plans are in English.
DEPOTS = [
    ("Basalt", "البازلت"), ("Cobalt", "الكوبالت"), ("Heron", "البلشون"), ("Maple", "القيقب"),
    ("Onyx", "العقيق"), ("Poppy", "الخشخاش"), ("Raven", "الغراب"), ("Topaz", "التوباز"),
    ("Coral", "المرجان"), ("Walnut", "الجوز"), ("Lotus", "اللوتس"), ("Eagle", "النسر"),
    ("Violet", "البنفسج"), ("Pepper", "الفلفل"), ("Flint", "الصوان"), ("Breeze", "النسيم"),
]  # fmt: skip
PARTS = [
    ("Brake", "المكابح"), ("Clutch", "القابض"), ("Gearbox", "ناقل الحركة"),
    ("Radiator", "المبرد"), ("Battery", "البطارية"), ("Headlight", "المصابيح الأمامية"),
    ("Wiper", "المساحات"), ("Tyre", "الإطارات"), ("Exhaust", "العادم"),
    ("Fuel pump", "مضخة الوقود"), ("Steering", "نظام التوجيه"), ("Suspension", "نظام التعليق"),
    ("Seat belt", "أحزمة الأمان"), ("Horn", "المنبه"), ("Air filter", "مرشح الهواء"),
    ("Alternator", "المولد"),
]  # fmt: skip
ACTIONS = [
    ("check", "فحص"), ("adjustment", "ضبط"), ("renewal", "تجديد"), ("lubrication", "تزييت"),
    ("calibration", "معايرة"), ("removal", "نزع"), ("test", "اختبار"), ("sealing", "إحكام"),
    ("polishing", "تلميع"), ("upgrade", "ترقية"),
]  # fmt: skip
SHARED = [
    ("Annual inspection", "الفحص السنوي"), ("Cabin cleaning", "تنظيف المقصورة"),
    ("Number plate change", "تغيير لوحة الأرقام"),
    ("Fire extinguisher refill", "تعبئة طفاية الحريق"),
    ("First aid kit refill", "تعبئة حقيبة الإسعافات"),
    ("Tracking device fitting", "تركيب جهاز التتبع"), ("Paint repair", "إصلاح الطلاء"),
    ("Towing to the depot", "السحب إلى المستودع"),
]  # fmt: skip
CREWS = [
    ("Night crew", "فريق الليل"), ("Day crew", "فريق النهار"), ("Outside garage", "كراج خارجي"),
    ("Chief mechanic", "كبير الميكانيكيين"), ("Apprentice", "المتدرب"),
]  # fmt: skip

HEADERS = (("Task", "Interval", "Done by", "Cost"), ("المهمة", "الفترة", "المنفذ", "التكلفة"))
SECTIONS = (
    ("1. Scope", "2. Tasks of this depot", "3. Tasks for every vehicle"),
    ("1. النطاق", "2. مهام هذا المستودع", "3. مهام كل مركبة"),
)
PROSE = (
    "This plan covers the vans and lorries kept at the {}. It says how often each task is done, "
    "who does it and what is charged to the department that uses the vehicle.",
    "تشمل هذه الخطة الشاحنات والمركبات الموجودة في {}. وهي تبين كل كم شهر تنفذ كل مهمة ومن "
    "ينفذها وما يدفعه القسم الذي يستعمل المركبة.",
)
FORMS = {
    "en": ("How often is the {} done?", "Who does the {}?", "What does the {} cost?"),
    "ar": ("كل كم شهر يتم {}؟", "من ينفذ {}؟", "كم تكلفة {}؟"),
}
NAMED = {"en": "At the {}, {}", "ar": "في {}، {}"}


@dataclass(frozen=True)
class Plan:
    arabic: bool
    # The depot's name in the language of the plan, and in the other one.
    depot: str
    other_depot: str
    own: Table
    shared: Table
    # The names of the tasks in the other language, in the order of the rows.
    own_other: tuple[str, ...]
    shared_other: tuple[str, ...]

    @property
    def title(self) -> str:
        return f"خطة الصيانة، {self.depot}" if self.arabic else f"{self.depot} maintenance plan"

    def docx(self) -> bytes:
        body = [
            table_set._title(self.title, self.arabic, 44),
            table_set._title(SECTIONS[self.arabic][0], self.arabic),
            table_set._paragraph(
                table_set._run(PROSE[self.arabic].format(self.depot), self.arabic), self.arabic
            ),
        ]
        for table in (self.own, self.shared):
            body += [table_set._title(table.section, self.arabic), table_set._table(table)]
        return table_set.docx(self.title, "".join(body))


def _name(pair: int, arabic: bool) -> str:
    """Every part meets every action once: 160 names, no two alike."""
    part, action = PARTS[pair % 16], ACTIONS[(pair // 16 + pair % 16) % 10]
    return f"{action[1]} {part[1]}" if arabic else f"{part[0]} {action[0]}"


def _row(name: str, n: int, arabic: bool) -> tuple[str, ...]:
    months, crew, cost = 3 + n * 5 % 22, CREWS[n * 3 % 5][arabic], 40 + n * 17 % 389
    if arabic:
        unit = "أشهر" if months <= 10 else "شهرا"
        return name, f"كل {months} {unit}", crew, f"{cost} دينارا"
    return name, f"Every {months} months", crew, f"JOD {cost}"


def _depot(n: int, arabic: bool) -> str:
    return f"مستودع {DEPOTS[n][1]}" if arabic else f"{DEPOTS[n][0]} depot"


def _plan(n: int) -> Plan:
    arabic = n >= 8

    def table(section: str, names: list[str], first: int) -> Table:
        rows = tuple(_row(name, first + k, arabic) for k, name in enumerate(names))
        widths = (3400, 1900, 2100, 1600)
        return Table(section, HEADERS[arabic], rows, widths, rtl=arabic, repeats=True)

    sections = SECTIONS[arabic]
    return Plan(
        arabic,
        _depot(n, arabic),
        _depot(n, not arabic),
        table(sections[1], [_name(n * ROWS + k, arabic) for k in range(ROWS)], n * ROWS),
        table(sections[2], [names[arabic] for names in SHARED], 1000 + n * 13),
        tuple(_name(n * ROWS + k, not arabic) for k in range(ROWS)),
        tuple(names[not arabic] for names in SHARED),
    )


PLANS = [_plan(n) for n in range(len(DEPOTS))]


def _ask(language: str, form: int, task: str, depot: str = "") -> str:
    question = FORMS[language][form % 3].format(task.lower())
    if not depot:
        return question
    if language == "en":
        question = question[0].lower() + question[1:]
    return NAMED[language].format(depot, question)


def questions(plan: Plan) -> list[tuple[str, str, str, tuple[str, ...]]]:
    """Kind, direction, question and row. "own": a task that one plan has. "named": a task that
    eight plans have, naming the depot. Each is asked in both languages."""
    here, there = ("ar", "en") if plan.arabic else ("en", "ar")
    asked = []
    for n, row in enumerate(plan.own.rows):
        asked.append(("own", here, _ask(here, n, row[0]), row))
        asked.append(("own", f"{there}->{here}", _ask(there, n, plan.own_other[n]), row))
    for n, row in enumerate(plan.shared.rows):
        asked.append(("named", here, _ask(here, n, row[0], plan.depot), row))
        asked.append(
            (
                "named",
                f"{there}->{here}",
                _ask(there, n, plan.shared_other[n], plan.other_depot),
                row,
            )
        )
    return asked
