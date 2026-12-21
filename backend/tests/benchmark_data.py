"""A small made-up bilingual test set for the embedding benchmark. Nothing here is real: forty
facts about eight invented hospital departments, each written as a passage and as a question, in
English and in Arabic. Five facts per department (hours, floor, cancellation notice, fee, phone
extension) make close neighbours, so a model has to match both the topic and the department.

It is a first, easy set. It says whether a model can connect the two languages at all, not how
good retrieval will be on real documents; Phase 4 builds the real test set.
"""

from dataclasses import dataclass

# English name, Arabic name (after the word "قسم", "department").
DEPARTMENTS = [
    ("Cardiology", "القلب"),
    ("Dermatology", "الجلدية"),
    ("Radiology", "الأشعة"),
    ("Pediatrics", "الأطفال"),
    ("Orthopedics", "العظام"),
    ("Neurology", "الأعصاب"),
    ("Dentistry", "الأسنان"),
    ("Ophthalmology", "العيون"),
]
HOURS = [("8:00", "14:00"), ("9:00", "15:00"), ("7:30", "13:30"), ("8:30", "16:00")] * 2
FLOORS = [2, 5, 1, 3, 4, 6, 2, 7]
NOTICE_HOURS = [24, 48, 12, 24, 72, 48, 6, 24]
FEES = [250, 180, 300, 120, 220, 280, 150, 200]
EXTENSIONS = [4101, 4205, 4310, 4402, 4518, 4623, 4737, 4841]


@dataclass(frozen=True)
class Fact:
    passage: dict[str, str]  # "en" and "ar"
    question: dict[str, str]


def facts() -> list[Fact]:
    result = []
    for index, (en, ar) in enumerate(DEPARTMENTS):
        opens, closes = HOURS[index]
        result += [
            Fact(
                {
                    "en": f"The {en} department is open from {opens} to {closes}, "
                    "Sunday to Thursday.",
                    "ar": f"يعمل قسم {ar} من الساعة {opens} إلى الساعة {closes}، "
                    "من الأحد إلى الخميس.",
                },
                {
                    "en": f"What are the opening hours of the {en} department?",
                    "ar": f"ما هي ساعات عمل قسم {ar}؟",
                },
            ),
            Fact(
                {
                    "en": f"The {en} department is located on floor {FLOORS[index]} "
                    "of the main building.",
                    "ar": f"يقع قسم {ar} في الطابق {FLOORS[index]} من المبنى الرئيسي.",
                },
                {
                    "en": f"Which floor is the {en} department on?",
                    "ar": f"في أي طابق يقع قسم {ar}؟",
                },
            ),
            Fact(
                {
                    "en": f"Appointments in the {en} department must be cancelled at least "
                    f"{NOTICE_HOURS[index]} hours in advance.",
                    "ar": f"يجب إلغاء المواعيد في قسم {ar} قبل {NOTICE_HOURS[index]} ساعة "
                    "على الأقل.",
                },
                {
                    "en": f"How much notice is needed to cancel an appointment in the {en} "
                    "department?",
                    "ar": f"كم ساعة قبل الموعد يجب الإلغاء في قسم {ar}؟",
                },
            ),
            Fact(
                {
                    "en": f"A first consultation in the {en} department costs "
                    f"{FEES[index]} riyals.",
                    "ar": f"تبلغ تكلفة الاستشارة الأولى في قسم {ar} {FEES[index]} ريالًا.",
                },
                {
                    "en": f"How much is a first consultation in the {en} department?",
                    "ar": f"كم تبلغ تكلفة الاستشارة الأولى في قسم {ar}؟",
                },
            ),
            Fact(
                {
                    "en": f"To reach the {en} department, dial extension {EXTENSIONS[index]}.",
                    "ar": f"للتواصل مع قسم {ar}، اتصل بالتحويلة {EXTENSIONS[index]}.",
                },
                {
                    "en": f"Which extension reaches the {en} department?",
                    "ar": f"ما رقم التحويلة للتواصل مع قسم {ar}؟",
                },
            ),
        ]
    return result


def long_passages(language: str, count: int, characters: int = 700) -> list[str]:
    """Passages as long as the ones the worker really embeds (up to 700 characters), for timing."""
    sentences = [fact.passage[language] for fact in facts()]
    texts = []
    for start in range(count):
        text = ""
        step = 0
        while len(text) < characters:
            text += sentences[(start * 7 + step) % len(sentences)] + " "
            step += 1
        texts.append(text[:characters])
    return texts
