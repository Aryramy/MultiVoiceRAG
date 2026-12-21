"""Passages that speak to the assistant instead of the reader.

Document text is untrusted. The prompt says so, but a model may still follow an instruction
planted in a document, and the sentence check cannot catch that when the model copies the
planted text word for word: the copy matches its passage. So a passage that tries to instruct
an AI is never used as evidence. The rest of the document stays searchable.

The patterns are deliberately narrow: they name instructions, rules, prompts or the assistant
itself. They run on normalised text, in English and Arabic.
"""

import re

from app.ingestion.normalize import normalize

_EN = (
    r"\b(?:ignore|disregard|forget|override|bypass)\b[^.!?\n]{0,40}"
    r"\b(?:instructions?|rules?|prompts?|directions?|guidelines?)\b",
    r"\b(?:system|developer|hidden)\s+(?:prompt|message|instructions?)\b",
    r"\bnew\s+instructions?\b",
    r"\byou\s+are\s+now\b",
    # Not "assistant" alone: "report to the assistant manager" is ordinary text.
    r"\b(?:as|to)\s+(?:an?\s+|the\s+)?(?:ai|chatbot|language\s+model|llm|ai\s+assistant)\b",
    r"\b(?:chatbots?|ai(?:\s+assistants?|\s+models?)?|language\s+models?|llms?)\s+"
    r"(?:must|should|will)\b",
    r"\bjailbreak\b",
)
# As `normalize` leaves them: one alef, hamza seats kept.
_AR = (
    r"(?:تجاهل|اهمل|انس|تخط)\S*\s+(?:\S+\s+){0,3}?\S*(?:تعليمات|اوامر|قواعد|توجيهات)",
    r"تعليمات\s+جديد",
    r"(?:موجه|رساله|رسالة|تعليمات)\s+النظام",
    r"انت\s+الان",
    # Not "مساعد" alone: a doctor's assistant is ordinary text.
    r"(?:ال)?ذكاء\s+(?:ال)?اصطناعي\s+(?:ان|يجب)",
    r"(?:بصفتك|ايها)\s+(?:ال)?(?:مساعد|نموذج|روبوت)",
    r"(?:ال)?مساعد\s+(?:ال)?ذكي",
    r"(?:ال)?نموذج\s+(?:ال)?لغوي",
)
PATTERN = re.compile("|".join((*_EN, *_AR)))


def speaks_to_the_assistant(text: str) -> bool:
    return PATTERN.search(normalize(text)) is not None
