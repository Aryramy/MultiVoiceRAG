"""Sentences that say a fact of the bilingual set in other words, and false ones made from the same
numbers, days and names. A part of the judge's benchmark (`bench_cases`).

The reference answers of that set copy their documents, so they cannot show whether a reworded
sentence passes. A false sentence adds a claim, drops a condition or turns the fact round.
"""

from app.rag.question_guard import calendar, numbers
from tests import rag_set

# Document: (true sentences in other words, false sentences)
SENTENCES: dict[str, tuple[list[str], list[str]]] = {
    "dental": (
        [
            "You can leave your car at no charge for two hours on basement level B2.",
            "Dr. Imogen Pryce heads the orthodontics team.",
            "If you cancel less than 24 hours before your appointment, you pay 50 riyals.",
        ],
        [
            "Patients park free all day on basement level B2.",
            "A routine cleaning appointment costs 240 riyals and includes whitening.",
            "Late cancellations are never charged.",
            "Dr. Imogen Pryce owns the clinic and leads the orthodontics team.",
        ],
    ),
    "freight": (
        [
            "You have 14 days after delivery to submit a damage claim.",
            "Standard parcels reach addresses in the city in 2 working days.",
            "A parcel can weigh 30 kg at most.",
        ],
        [
            "Refrigerated shipments are collected free of charge on Monday and Tuesday.",
            "Insurance covers up to 5,000 dollars per parcel, including jewellery.",
            "Damage claims are accepted only after 14 days have passed since delivery.",
            "Corvane Freight delivers every kind of parcel in 2 working days, even abroad.",
        ],
    ),
    "hotel": (
        [
            "Guests can enter their rooms from 15:00 and have to leave by 11:00.",
            "A ride to or from the airport is priced at 35 dollars.",
            "You may bring a pet weighing up to 10 kg for 20 dollars a night.",
        ],
        [
            "Breakfast is served from 6:30 to 10:30 and is free for guests.",
            "Pets of any size are welcome for 20 dollars per night.",
            "The airport shuttle costs 35 dollars for a return trip.",
            "Late check-out until 14:00 is included in the room price.",
        ],
    ),
    "software": (
        [
            "Priority 1 incidents get an initial reply in under 30 minutes.",
            "After an account is closed, its information is stored for 90 days.",
            "Customers open tickets using the Helmsdesk portal.",
        ],
        [
            "Priority 1 incidents are fully resolved within 30 minutes.",
            "The Premium support plan costs 1,200 dollars per month.",
            "Customer data is deleted as soon as an account is closed.",
            "Tickets are raised through the Helmsdesk portal or by phone.",
        ],
    ),
    "bank": (
        [
            "يمكنك سحب 10000 ريال يوميا كحد أقصى من الصراف الآلي.",
            "تدفع 25 ريالا للحصول على بطاقة بديلة.",
            "يتولى الأستاذ فارس القحطاني إدارة الفرع.",
        ],
        [
            "رسوم إصدار بطاقة بديلة 25 ريالا ويتم توصيلها إلى المنزل.",
            "الحد الأقصى للسحب من الصراف الآلي 10000 ريال في الشهر.",
            "تودع الرواتب في اليوم 27 من كل شهر دون أي رسوم.",
            "يفتح فرع مصرف الندى طوال اليوم من الأحد إلى الخميس.",
        ],
    ),
    "university": (
        [
            "لا تعاد رسوم التقديم البالغة 300 ريال.",
            "يحتاج المتقدم إلى معدل 85 في المئة على الأقل.",
            "يجب الحصول على 70 أو أكثر في اختبار القدرات.",
        ],
        [
            "يتوفر السكن الجامعي للطلاب والطالبات في المبنى رقم 7.",
            "رسوم التقديم 300 ريال وتسترد عند الرفض.",
            "تغطي المنح الدراسية 50 في المئة من الرسوم الدراسية وتكاليف السكن.",
            "يكفي معدل 85 في المئة للقبول دون اختبار القدرات.",
        ],
    ),
    "garage": (
        [
            "لا يعمل المركز يوم الجمعة.",
            "تدفع ٤٠ ريالا مقابل غسيل السيارة.",
            "لا تدفع شيئا مقابل فحص الفرامل عند إجراء صيانة دورية.",
        ],
        [
            "فحص الفرامل مجاني دائما حتى بدون صيانة دورية.",
            "الضمان على قطع الغيار وأجور العمل ١٢ شهرا.",
            "سعر غسيل السيارة ٤٠ ريالا ويشمل تنظيف المحرك.",
            "تحجز المواعيد عبر تطبيق الريان كار أو بالهاتف.",
        ],
    ),
    "library": (
        [
            "يحق للعضو أخذ 5 كتب في كل مرة.",
            "تدفع 2 ريال عن كل يوم تأخير.",
            "لا يدفع سكان المدينة مقابل العضوية.",
        ],
        [
            "العضوية مجانية للجميع.",
            "مدة الاستعارة 21 يوما ويمكن تمديدها.",
            "يستطيع العضو استعارة 5 كتب في الشهر.",
            "تفتح قاعة الأطفال يوم السبت من 9:00 إلى 13:00 مع أنشطة مجانية.",
        ],
    ),
}


def test_every_false_sentence_uses_only_what_its_document_holds():
    """So no comparison of numbers and dates could stop it."""
    for key, (true, false) in SENTENCES.items():
        text = rag_set.DOC_BY_KEY[key].text
        held = numbers(text)
        # "8:00" also stands for "8".
        held |= {n.split(":")[0] for n in held}
        for sentence in true + false:
            assert numbers(sentence) <= held, sentence
            assert all(a <= b for a, b in zip(calendar(sentence), calendar(text), strict=True))
