"""Every fixed text the assistant says, in English and Arabic. The answer's language follows the
question, not the screen, so these come from the backend and voice can speak them too.

Greeting replies make no factual claim: they say only what the assistant is for.
"""

REFUSALS = {
    "no_evidence": {
        "en": "I could not find this in the documents you can open, so I cannot answer it.",
        "ar": "لم أجد هذا في المستندات المتاحة لك، لذلك لا أستطيع الإجابة عنه.",
    },
    "answer_unconfirmed": {
        "en": "I could not confirm an answer in the documents, so I am not giving one.",
        "ar": "لم أتمكن من التحقق من إجابة في المستندات، لذلك لن أقدّم إجابة.",
    },
    "no_answer_model": {
        "en": "Questions cannot be answered yet: an admin needs to choose an answer model.",
        "ar": "لا يمكن الإجابة عن الأسئلة بعد: يجب أن يختار أحد المشرفين نموذج الإجابة.",
    },
    "model_not_allowed": {
        "en": "The chosen answer model is not allowed by this workspace's data rules.",
        "ar": "نموذج الإجابة المختار غير مسموح به وفق قواعد البيانات في مساحة العمل هذه.",
    },
    "no_check_model": {
        "en": "Questions cannot be answered yet: an admin needs to choose a model that checks "
        "every answer against the documents.",
        "ar": "لا يمكن الإجابة عن الأسئلة بعد: يجب أن يختار أحد المشرفين نموذجًا يتحقق من كل إجابة "
        "في المستندات.",
    },
    "no_local_check": {
        "en": "This workspace uses only its own servers, and no model that runs there can check "
        "answers reliably enough yet, so I cannot answer.",
        "ar": "تستخدم مساحة العمل هذه خوادمها فقط، ولا يوجد بعد نموذج يعمل عليها ويتحقق من "
        "الإجابات بدرجة موثوقة كافية، لذلك لا أستطيع الإجابة.",
    },
    "check_not_allowed": {
        "en": "The model chosen to check answers is not allowed by this workspace's data rules.",
        "ar": "نموذج التحقق من الإجابات غير مسموح به وفق قواعد البيانات في مساحة العمل هذه.",
    },
    "check_unavailable": {
        "en": "The answer could not be checked against the documents just now. Try again.",
        "ar": "تعذّر التحقق من الإجابة في المستندات الآن. حاول مرة أخرى.",
    },
    "quota_reached": {
        "en": "You have reached today's question limit. Try again tomorrow.",
        "ar": "لقد وصلت إلى حد الأسئلة لهذا اليوم. حاول مرة أخرى غدًا.",
    },
    "question_too_long": {
        "en": "That question is too long. Ask it in fewer words.",
        "ar": "هذا السؤال طويل جدًا. اطرحه بكلمات أقل.",
    },
    "search_failed": {
        "en": "Searching the documents failed, so I cannot answer now. Try again.",
        "ar": "تعذّر البحث في المستندات، لذلك لا أستطيع الإجابة الآن. حاول مرة أخرى.",
    },
    "generation_failed": {
        "en": "The answer model could not be reached or returned an error. Try again.",
        "ar": "تعذّر الوصول إلى نموذج الإجابة أو أعاد خطأ. حاول مرة أخرى.",
    },
    "model_refused": {
        "en": "The answer model's provider did not accept the request. Ask an admin to check the "
        "chosen answer model.",
        "ar": "لم يقبل مزوّد نموذج الإجابة الطلب. اطلب من أحد المشرفين مراجعة نموذج الإجابة "
        "المختار.",
    },
    "model_unavailable": {
        "en": "The chosen answer model is no longer available. Ask an admin to choose another.",
        "ar": "لم يعد نموذج الإجابة المختار متاحًا. اطلب من أحد المشرفين اختيار نموذج آخر.",
    },
    "provider_no_credit": {
        "en": "The account with the answer model's provider has too little credit. Ask an admin to "
        "add some.",
        "ar": "رصيد الحساب لدى مزوّد نموذج الإجابة غير كافٍ. اطلب من أحد المشرفين إضافة رصيد.",
    },
    "provider_no_private_host": {
        "en": "No host that agrees not to keep your data offers the answer model now. Ask an admin "
        "to choose another.",
        "ar": "لا توجد الآن جهة استضافة تلتزم بعدم الاحتفاظ ببياناتك وتوفّر نموذج الإجابة. اطلب من "
        "أحد المشرفين اختيار نموذج آخر.",
    },
    "provider_rate_limited": {
        "en": "The answer model's provider has reached its request limit. Try again in a minute.",
        "ar": "بلغ مزوّد نموذج الإجابة حدّ الطلبات. حاول مرة أخرى بعد دقيقة.",
    },
}
# Provider errors with a text of their own. The rest are `generation_failed`.
PROVIDER_CODES = {
    "model_refused",
    "model_unavailable",
    "provider_no_credit",
    "provider_no_private_host",
    "provider_rate_limited",
}

STOPPED = {
    "en": "I stopped here: the rest could not be confirmed in the documents.",
    "ar": "توقفت هنا: لم أتمكن من التحقق من بقية الإجابة في المستندات.",
}

# In standard mode, when the answer model fails after part of the answer was sent.
CUT_OFF = {
    "en": "The answer was cut off because the answer model stopped responding. Try again.",
    "ar": "انقطعت الإجابة لأن نموذج الإجابة توقف عن الاستجابة. حاول مرة أخرى.",
}

# Spoken when the first sentence takes long. Says nothing about the answer.
CHECKING = {
    "en": "One moment, I am checking the documents.",
    "ar": "لحظة من فضلك، أتحقق من المستندات.",
}

GREETINGS = {
    "greeting": {
        "en": "Hello. Ask me a question about this workspace's documents.",
        "ar": "مرحبًا. اطرح عليّ سؤالًا عن مستندات مساحة العمل هذه.",
    },
    "thanks": {
        "en": "You are welcome. Ask another question whenever you like.",
        "ar": "على الرحب والسعة. اطرح سؤالًا آخر متى شئت.",
    },
    "goodbye": {
        "en": "Goodbye.",
        "ar": "مع السلامة.",
    },
}


def refusal(code: str, language: str) -> str:
    return REFUSALS.get(code, REFUSALS["generation_failed"])[language]
