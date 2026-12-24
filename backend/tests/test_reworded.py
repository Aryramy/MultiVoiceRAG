"""Should a sentence that says the same in other words pass, when the entailment model is very
sure? Measured with the real models, on the documents of the bilingual set.

The reference answers of that set copy their documents, so it cannot show what the word rule
costs, nor what it stops. Here each true sentence rewords a fact. Each false one uses only
numbers, days and names of its document, so those checks cannot stop it: it adds a claim, drops a
condition or turns the fact round.

The value and the rule were fixed before the first run: 0.95, and not one false sentence more
than today may pass. Runs only with VR_RAG_EVAL=1.
"""

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from app.adapters.embeddings import build_embedder
from app.adapters.verifiers import build_verifier
from app.core.config import Settings
from app.rag.check import Passage, assess, by_sentence, check_sentence
from tests import rag_set
from tests.conftest import MASTER_KEY

REWORDED = 0.95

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
    """So that only the word rule and the entailment model can stop it."""
    from app.rag.check import _calendar, numbers, passage_numbers

    for key, (true, false) in SENTENCES.items():
        text = rag_set.DOC_BY_KEY[key].text
        for sentence in true + false:
            assert numbers(sentence) <= passage_numbers(text), sentence
            assert all(a <= b for a, b in zip(_calendar(sentence), _calendar(text), strict=True))


def save(text: str) -> None:
    Path(os.environ.get("VR_REWORDED_OUTPUT", "reworded.json")).write_text(text, encoding="utf-8")


@pytest.mark.skipif(os.environ.get("VR_RAG_EVAL") != "1", reason="set VR_RAG_EVAL=1")
async def test_rewording_lets_true_sentences_through_and_no_false_ones(tmp_path):
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        master_key=MASTER_KEY,
        secret_key="test-secret-key-for-this-check-only",
    )
    embedder, verifier = build_embedder(settings), build_verifier(settings)
    limits = embedder.thresholds
    today = replace(verifier.thresholds, min_entailment_reworded=None)
    changed = replace(today, min_entailment_reworded=REWORDED)
    rows = []
    for key, (true, false) in SENTENCES.items():
        doc = rag_set.DOC_BY_KEY[key]
        passages = {1: Passage(1, doc.text, (await embedder.embed([doc.text]))[0])}
        for holds, sentence in [(True, s) for s in true] + [(False, s) for s in false]:
            marked = f"{sentence.rstrip('.')} [1]."
            before = await check_sentence(marked, passages, embedder, limits, verifier, today)
            after = await check_sentence(marked, passages, embedder, limits, verifier, changed)
            measured = await assess(marked, passages, embedder, verifier)
            if measured.code is None:
                measured = await by_sentence(measured, marked, passages, limits, verifier)
            rows.append(
                {
                    "doc": key,
                    "language": doc.language,
                    "true": holds,
                    "before": before.code or "sent",
                    "after": after.code or "sent",
                    "words": measured.support,
                    "entailment": max(measured.entailment, default=None),
                    "sentence": sentence,
                }
            )
    counts = {
        f"{language} {'true' if holds else 'false'}": {
            "n": len(part),
            "sent_before": sum(r["before"] == "sent" for r in part),
            "sent_after": sum(r["after"] == "sent" for r in part),
        }
        for language in ("en", "ar")
        for holds in (True, False)
        if (part := [r for r in rows if r["language"] == language and r["true"] is holds])
    }
    save(json.dumps({"counts": counts, "rows": rows}, ensure_ascii=False, indent=1))
    print(counts)
    worse = [
        r["sentence"]
        for r in rows
        if not r["true"] and r["after"] == "sent" and r["before"] != "sent"
    ]
    assert not worse, worse
