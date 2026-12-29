"""Asking and saving, shared by text and voice.

`add_question` saves the question, the pipeline answers it, and a `Delivery` collects what the
pipeline let out and saves what the member received: all of it for text, only the sentences
played in full for voice.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Citation, Conversation, Message, MessageRole
from app.db.session import Database, Scope
from app.rag.language import detect
from app.rag.pipeline import Asker, Fixed, Refused, SentenceOut, Stopped, Understood
from app.rag.router import Turn

TITLE_CHARS = 80
# Messages read back for a follow-up question, answers included. More than are used, because
# greetings do not count.
EARLIER_READ = 20

Part = Fixed | SentenceOut | Refused | Stopped


@dataclass(frozen=True)
class Asked:
    conversation_id: uuid.UUID
    # The member's earlier questions in this conversation, oldest first.
    earlier: tuple[Turn, ...]


class ConversationNotFound(Exception):
    """It does not exist, or belongs to someone else. The two must look the same."""


def _title(question: str) -> str:
    line = " ".join(question.split())
    return line if len(line) <= TITLE_CHARS else line[: TITLE_CHARS - 1] + "…"


async def own_conversation(
    session: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID
) -> Conversation:
    conversation = await session.scalar(
        select(Conversation).where(
            Conversation.id == conversation_id, Conversation.user_id == user_id
        )
    )
    if conversation is None:
        raise ConversationNotFound
    return conversation


async def _earlier(session: AsyncSession, conversation_id: uuid.UUID) -> tuple[Turn, ...]:
    """The last questions with the documents their answers cited. Never an answer's text."""
    messages = (
        await session.execute(
            select(Message.id, Message.role, Message.text)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at.desc(), Message.role)
            .limit(EARLIER_READ)
        )
    ).all()[::-1]
    cited: dict[uuid.UUID, list[uuid.UUID]] = {}
    for message_id, document_id in await session.execute(
        select(Citation.message_id, Citation.document_id)
        .where(Citation.message_id.in_([m.id for m in messages]))
        .order_by(Citation.marker)
    ):
        cited.setdefault(message_id, []).append(document_id)
    turns: list[Turn] = []
    for message in messages:
        if message.role == MessageRole.USER.value:
            turns.append(Turn(message.text))
        elif turns:
            found = (*turns[-1].documents, *cited.get(message.id, ()))
            turns[-1] = Turn(turns[-1].question, tuple(dict.fromkeys(found)))
    return tuple(turns)


async def add_question(
    session: AsyncSession, asker: Asker, question: str, conversation_id: uuid.UUID | None
) -> Asked:
    """Saves the question. Commits: no transaction stays open while the answer is written."""
    earlier: tuple[Turn, ...] = ()
    if conversation_id is not None:
        conversation = await own_conversation(session, asker.user_id, conversation_id)
        conversation.updated_at = datetime.now(UTC)
        earlier = await _earlier(session, conversation.id)
    else:
        conversation = Conversation(id=uuid.uuid4(), user_id=asker.user_id, title=_title(question))
        session.add(conversation)
    session.add(
        Message(
            conversation_id=conversation.id,
            role=MessageRole.USER.value,
            text=question,
            language=detect(question, asker.screen_language),
            source=asker.source,
        )
    )
    asked = Asked(conversation.id, earlier)
    await session.commit()
    return asked


class Delivery:
    """What the pipeline let out for one question, in order."""

    def __init__(self, asker: Asker, conversation_id: uuid.UUID) -> None:
        self.asker, self.conversation_id = asker, conversation_id
        self.parts: list[Part] = []
        self.understood_as: str | None = None

    def add(self, part: Part | Understood) -> None:
        if isinstance(part, Understood):
            self.understood_as = part.text
        else:
            self.parts.append(part)

    async def save(
        self, database: Database, count: int | None = None, interrupted: bool = False
    ) -> uuid.UUID | None:
        """Saves the first `count` parts as the answer, or all of them. Nothing received, nothing
        saved."""
        parts = self.parts if count is None else self.parts[:count]
        if not parts:
            return None
        last = parts[-1]
        refusal = last.code if isinstance(last, Refused) else None
        stopped = isinstance(last, Stopped)
        texts = [part.text for part in parts]
        # The sentences, then the refusal or the stop notice on its own line.
        if refusal or stopped:
            text = "\n\n".join(t for t in (" ".join(texts[:-1]), texts[-1]) if t)
        else:
            text = " ".join(texts)
        cited = {
            p.number: p for part in parts if isinstance(part, SentenceOut) for p in part.citations
        }
        scope = Scope(self.asker.workspace_id, self.asker.user_id)
        async with database.session(scope) as session:
            message = Message(
                id=uuid.uuid4(),
                conversation_id=self.conversation_id,
                role=MessageRole.ASSISTANT.value,
                text=text,
                language=detect(text, self.asker.screen_language),
                source=self.asker.source,
                refusal=refusal,
                stopped=stopped,
                interrupted=interrupted,
                understood_as=self.understood_as,
            )
            session.add(message)
            await session.flush()
            session.add_all(
                Citation(
                    message_id=message.id,
                    marker=p.number,
                    chunk_id=p.chunk_id,
                    document_id=p.document_id,
                    version_id=p.version_id,
                    page_start=p.page_start,
                    page_end=p.page_end,
                )
                for p in cited.values()
            )
            await session.commit()
            return message.id
