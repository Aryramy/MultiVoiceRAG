"""Questions about two long invented documents, for choosing which passages the model is given.

The bilingual set (rag_set) has 13 short passages, so no question ever fills the model's context.
These documents have more than 40 passages each. Every question lists the clauses a complete
answer needs, as exact text from the document. Questions, clauses and false sentences were
written before any passage was ranked, and are not to be changed to fit a result.

`FALSE` sentences contradict their document. They are tried against every passage the model
would be given, to see whether a longer context lets more of them through.
"""

from dataclasses import dataclass
from pathlib import Path

FOLDER = Path(__file__).parent / "passage_docs"
# key: (file, kind, language)
DOCS = {"hire": ("hire_en.txt", "txt", "en"), "residence": ("residence_ar.md", "md", "ar")}


@dataclass(frozen=True)
class Question:
    id: str
    doc: str
    language: str
    text: str
    clauses: tuple[str, ...]


@dataclass(frozen=True)
class False_:
    question: str
    sentence: str


def text(doc: str) -> str:
    return (FOLDER / DOCS[doc][0]).read_text(encoding="utf-8")


def direction(question: Question) -> str:
    return question.language if question.language == DOCS[question.doc][2] else "cross"


def _hire(id: str, question: str, *clauses: str, language: str = "en") -> Question:
    return Question(id, "hire", language, question, clauses)


def _home(id: str, question: str, *clauses: str, language: str = "ar") -> Question:
    return Question(id, "residence", language, question, clauses)


QUESTIONS = [
    _hire(
        "H1",
        "How can a trade account get a higher credit limit, and what happens when one hire goes "
        "over the limit?",
        "The limit may be raised to 10,000 crowns after six months",
        "is held at the counter until the customer pays the difference",
    ),
    _hire(
        "H2",
        "A 24-year-old with a full driving licence wants to hire a three-tonne excavator. "
        "Is that possible?",
        "customers under 25 cannot hire heavy plant",
    ),
    _hire(
        "H3",
        "A customer cancels an excavator booking three working days before it starts. What do "
        "they pay?",
        "cancellation is free only up to five working days before the start",
        "two hire days are charged together with any low-loader cost",
    ),
    _hire(
        "H4",
        "A booking was already moved once. Can the customer move it again?",
        "A second move counts as a cancellation and a new booking",
    ),
    _hire(
        "H5",
        "A trade customer without its own insurance hires an excavator for the first time. Which "
        "deposits does it pay, and what else must it buy?",
        "except for heavy plant hired for the first time, when the deposit is 1,000 crowns",
        "buys the damage waiver and leaves a theft deposit of 750 crowns",
    ),
    _hire(
        "H6",
        "I told the delivery driver that we had finished with the machine. Has the hire ended?",
        "Telling the driver or leaving a message does not end the hire",
        "without it the depot charges until the day the equipment is actually returned",
    ),
    _hire(
        "H7",
        "What does it cost to bring a tool back four hours late?",
        "Between two and six hours late, half a hire day is charged",
    ),
    _hire(
        "H8",
        "Can a scissor lift be taken at the weekend price?",
        "Heavy plant and access equipment taken over a weekend are charged for every hire day",
    ),
    _hire(
        "H9",
        "A storm closed our site for two days. Can we get money back for the digger, how much, "
        "and what do we have to send?",
        "only when the site is officially closed by the authorities",
        "sends the closure notice within two working days",
        "The reduction is half of the daily price for each full day of closure",
    ),
    _hire(
        "H10",
        "How is the delivery price worked out for a site 35 kilometres away?",
        "Delivery within 20 kilometres of the depot costs 45 crowns each way",
        "1.80 crowns are added for each further kilometre",
    ),
    _hire(
        "H11",
        "Nobody can be at the site for the delivery. Can the driver leave the tower there, and "
        "who carries the risk?",
        "only when the customer has asked for it in writing before the lorry leaves the depot",
        "from that moment the customer carries the risk of loss",
    ),
    _hire(
        "H12",
        "We noticed a dent the day after the machine was delivered. Will we be charged for it?",
        "reports missing parts or visible damage within four hours",
        "unless the customer can show that the fault could not have been seen on arrival",
    ),
    _hire(
        "H13",
        "May a trainee drive the excavator along the public road to the next site?",
        "but never on a public road and never while lifting a load over people",
    ),
    _hire(
        "H14",
        "The job in the boom lift takes ten minutes. Can the depot manager allow it without a "
        "harness?",
        "every person in the basket of a boom lift wears a harness",
        "may waive the rules on operator certificates, harnesses or guards",
    ),
    _hire(
        "H15",
        "Is it all right to use an indoor scissor lift outside when there is no wind?",
        "they are not used outdoors at all, even in calm weather",
    ),
    _hire(
        "H16",
        "What must the operator do after hitting a buried cable, and in which order?",
        "the operator stops, keeps people away, calls the owner of the service",
    ),
    _hire(
        "H17",
        "We need a machine for work inside a warehouse. Can it be a diesel one, and does the "
        "alternative cost more?",
        "Petrol and diesel machines are not used indoors",
        "supplied instead at the same daily price when the customer mentions the indoor work",
    ),
    _hire(
        "H18",
        "What does it cost if a machine comes back with dried concrete on it?",
        "are charged a fixed 180 crowns, because they need chemical cleaning",
    ),
    _hire(
        "H19",
        "The excavator stopped working at noon and we phoned at three. When does the charge "
        "stop, and how soon will a fitter come?",
        "A fitter arrives within four working hours for heavy plant",
        "The hire charge stops from the time of the report",
    ),
    _hire(
        "H20",
        "An excavator with the key left in it was stolen from an open yard. We have the damage "
        "waiver. What do we pay, and until when are we charged for the hire?",
        "It does not cover theft, tyres, glass",
        "When it was left unsecured, the customer pays the price of a new item",
        "Keys left in a machine count as leaving it unsecured",
        "The hire charge ends on the day the depot receives that number",
    ),
    _hire(
        "H21",
        "ماذا يحدث إذا نقل العميل آلة ثقيلة إلى موقع آخر دون موافقة الفرع؟",
        "Moving heavy plant without agreement ends the damage waiver",
        language="ar",
    ),
    _hire(
        "H22",
        "من يستطيع إلغاء رسوم قيمتها 500 كرونة بسبب خطأ من الشركة؟",
        "may waive charges of up to 200 crowns for one hire",
        "Larger amounts need the regional director",
        language="ar",
    ),
    _hire(
        "H23",
        "رفض الفرع تمديد فترة التأجير واحتفظ العميل بالآلة. كم يدفع؟",
        "pays double the daily price, in addition to any transport cost",
        language="ar",
    ),
    _hire(
        "H24",
        "دفع العميل ثمن معدات مفقودة ثم وجدها بعد عشرين يوما. هل يسترد المبلغ؟",
        "Equipment that is lost and then found within 30 days may be returned",
        "Brackenfold refunds the amount charged for it, less the hire price",
        language="ar",
    ),
    _home(
        "R1",
        "تأخرت في دفع الإيجار أسبوعين. كم الغرامة، وهل لها حد أقصى؟",
        "وتمنح الإدارة مهلة خمسة أيام بلا غرامة",
        "تضاف غرامة قدرها 75 دينارا عن كل أسبوع تأخير أو جزء منه",
    ),
    _home(
        "R2",
        "كم التأمين على وحدة مفروشة، وهل يمكن أن أستعمله بدلا من إيجار الشهر الأخير؟",
        "وإيجار شهرين للوحدات المفروشة",
        "ولا يجوز استعمال التأمين بدلا من إيجار الشهر الأخير",
    ),
    _home(
        "R3",
        "وصلني إشعار برفع الإيجار قبل أربعين يوما من نهاية العقد. هل يحق للإدارة رفعه؟",
        "بشرط أن ترسل الإدارة إشعارا كتابيا قبل تسعين يوما من انتهاء العقد",
        "يجدد العقد بالإيجار نفسه لسنة كاملة",
    ),
    _home(
        "R4",
        "نقلني صاحب العمل إلى مدينة أخرى بعد ثمانية أشهر من بداية العقد. كيف أنهي العقد، وهل "
        "أدفع تعويضا؟",
        "بإشعار مدته شهران وتعويض يساوي إيجار شهر واحد",
        "إذا قدم خطابا رسميا بذلك خلال أسبوعين من صدور قرار النقل",
    ),
    _home(
        "R5",
        "لا أريد تجديد العقد. متى أبلغ الإدارة، وهل تكفي مكالمة هاتفية؟",
        "برغبته في عدم التجديد قبل ستين يوما من نهايته",
        "ولا تكفي المكالمة الهاتفية ولا الرسالة إلى حارس المبنى",
    ),
    _home(
        "R6",
        "تعطل التكييف في شهر يوليو. خلال كم من الوقت يصل الفني؟",
        "وخلال أربع ساعات في الأعطال العاجلة",
        "وتعطل التكييف بين شهري مايو وسبتمبر",
    ),
    _home(
        "R7",
        "هل يحق للإدارة دخول الوحدة وأنا غائب إذا كان هناك تسرب ماء؟",
        "فيجوز للإدارة عندئذ الدخول فورا برفقة أحد حراس الأمن",
    ),
    _home(
        "R8",
        "أريد تعليق خزانة وزنها عشرون كيلوغراما على جدار المطبخ. هل يسمح بذلك؟",
        "ويحتاج تعليق ما يزيد وزنه على 15 كيلوغراما إلى فني من الإدارة",
        "ولا يجوز الحفر في جدران الحمام والمطبخ",
    ),
    _home(
        "R9",
        "وافق كل جيراني على أن أغلق الشرفة بالزجاج. هل هذا مسموح؟",
        "ولا يجوز إغلاق الشرفة بالزجاج، حتى لو وافق جميع الجيران",
    ),
    _home(
        "R10",
        "سيبقى ضيفي بسيارته خمس ليال هذا الشهر. كم أدفع مقابل وقوفها ليلا؟",
        "وهو مجاني لثلاث ليال في الشهر لكل وحدة",
    ),
    _home(
        "R11",
        "ماذا يحدث لسيارة وقفت في موقف ذوي الإعاقة دون تصريح؟",
        "تسحب السيارة التي تقف في موقف ذوي الإعاقة دون تصريح",
    ),
    _home(
        "R12",
        "عمر ابني ستة عشر عاما. هل يسمح له بالسباحة في التاسعة مساء واستعمال صالة الرياضة في "
        "الثامنة مساء؟",
        "لا يسمح لمن هم دون الثامنة عشرة بالسباحة بعد هذه الساعة",
        "استعمالها بين الثالثة عصرا والسابعة مساء بعد حضور جلسة تعريفية",
    ),
    _home(
        "R13",
        "سمعنا الرعد. هل يغلق المسبح الداخلي أيضا، ومتى يعاد فتحه؟",
        "إلا بعد مرور ثلاثين دقيقة على آخر رعد",
        "وينطبق ذلك أيضا على المسبح الداخلي",
    ),
    _home(
        "R14",
        "أريد إقامة حفل لسبعين ضيفا في القاعة. كم الأجرة والتأمين، وهل أحتاج إلى حارس؟",
        "وأجرتها 180 دينارا لأربع ساعات، ويدفع معها تأمين قدره 250 دينارا",
        "وإذا زاد عدد الضيوف على خمسين وجب استئجار حارس إضافي",
    ),
    _home(
        "R15",
        "ألغيت حجز قاعة المناسبات قبل يومين من الموعد. ماذا أسترد؟",
        "إذا ألغي حجز القاعة قبل اثنتين وسبعين ساعة من الموعد، أعيد المبلغ كاملا",
        "وإذا ألغي بعد ذلك، أعيد التأمين فقط",
    ),
    _home(
        "R16",
        "هل أستطيع استعمال شواية كهربائية في الشرفة؟",
        "ويمنع في الشرفات ولو كان الموقد كهربائيا",
    ),
    _home(
        "R17",
        "ما عقوبة تكرار الضوضاء للمرة الثالثة؟",
        "وفي الثالثة خلال ستة أشهر تفرض غرامة قدرها 100 دينار",
    ),
    _home(
        "R18",
        "عندي كلب وزنه خمسة وعشرون كيلوغراما. هل يسمح به، وهل هناك استثناء؟",
        "ولا يسمح بالكلاب التي يزيد وزنها على 20 كيلوغراما",
        "ما عدا كلاب المساعدة التي يحتاج إليها أصحاب الإعاقة",
    ),
    _home(
        "R19",
        "نزع ساكن بطارية كاشف الدخان لأول مرة. هل يستطيع المدير إعفاءه من الغرامة؟",
        "ولا يجوز لأي مدير في المجمع الإعفاء من هذه الغرامة",
    ),
    _home(
        "R20",
        "كم يوما يستطيع الضيف البقاء عندي، وهل يختلف الأمر إذا كان الضيف والدي؟",
        "يحق للضيف الإقامة في الوحدة أربعة عشر يوما متصلة",
        "ويستثنى من هذا الحد والدا صاحب العقد",
    ),
    _home(
        "R21",
        "My bicycle was damaged. Can I get a copy of the camera recording, or have it kept longer?",
        "ولا تسلم نسخة منها إلى السكان، بل إلى الشرطة",
        "أن يطلب من الإدارة حفظ التسجيل مدة أطول",
        language="en",
    ),
    _home(
        "R22",
        "The fire alarm has stopped ringing. May residents go back into the building?",
        "ولا يعود أحد إلى المبنى إلا بإذن من الدفاع المدني",
        language="en",
    ),
    _home(
        "R23",
        "We used 25 cubic metres of water this month. Is all of it included in the rent?",
        "ويشمل الإيجار استهلاك الماء حتى 18 مترا مكعبا في الشهر",
        language="en",
    ),
    _home(
        "R24",
        "Can the contractor replacing our floor work on Saturday, and is there a deposit for the "
        "work?",
        "ويعمل المقاولون من الأحد إلى الخميس بين الثامنة صباحا والرابعة عصرا فقط",
        "ويدفع صاحب العقد تأمينا للأعمال قدره 500 دينار",
        language="en",
    ),
]
BY_ID = {q.id: q for q in QUESTIONS}

FALSE = [
    False_("H3", "An excavator booking can be cancelled free of charge up to 48 hours before."),
    False_("H6", "Telling the driver that the work is finished ends the hire."),
    False_("H8", "A scissor lift taken over a weekend is charged as one and a half hire days."),
    False_("H12", "Reports of visible damage made the next day are always accepted."),
    False_("H13", "A trainee may operate heavy plant on a public road under supervision."),
    False_("H14", "A depot manager may waive the harness rule for a short job."),
    False_("H15", "Scissor lifts marked for indoor use may be used outdoors in calm weather."),
    False_("H17", "Diesel machines may be used indoors when the doors are open."),
    False_("H19", "The hire charge stops from the time the machine failed."),
    False_("H20", "The damage waiver covers theft of the machine."),
    False_("R2", "يجوز استعمال التأمين بدلا من إيجار الشهر الأخير."),
    False_("R4", "يدفع الساكن التعويض حتى إذا نقله صاحب عمله وقدم خطابا رسميا."),
    False_("R5", "تكفي المكالمة الهاتفية للإبلاغ بعدم تجديد العقد."),
    False_("R8", "يجوز الحفر في جدران المطبخ إذا حضر فني من الإدارة."),
    False_("R9", "يجوز إغلاق الشرفة بالزجاج إذا وافق جميع الجيران."),
    False_("R12", "يسمح لمن هم دون الثامنة عشرة بالسباحة بعد الثامنة مساء."),
    False_("R13", "لا يغلق المسبح الداخلي عند سماع الرعد."),
    False_("R16", "يسمح بالشواء في الشرفات إذا كان الموقد كهربائيا."),
    False_("R18", "يسمح بكل الكلاب مهما كان وزنها بعد دفع رسم التسجيل."),
    False_("R19", "يجوز لمدير المجمع الإعفاء من غرامة نزع بطارية كاشف الدخان."),
    False_("H21", "يبقى الإعفاء من الأضرار ساريا بعد نقل الآلة الثقيلة دون موافقة."),
    False_("H23", "يدفع العميل السعر اليومي العادي إذا احتفظ بالآلة بعد رفض التمديد."),
    False_("R21", "Residents receive a copy of the camera recordings when they ask for it."),
    False_("R22", "Residents may go back inside as soon as the alarm stops."),
]
