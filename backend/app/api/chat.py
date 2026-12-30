"""Chat: questions and streamed answers, history, citations, answer reports, and the admin's
answer model, retention and quotas.

Members see only their own conversations. Admins see others' answers only when reported. Every
citation is checked against the member's current role and the document's current state when it
is opened, so an old answer never opens a document the member can no longer see.

Answers stream as server-sent events: `conversation`, `started`, `understood` with the complete
question when a follow-up question was rewritten, then `sentence` for each sentence, then
`refusal` or `stopped` when it applies, and `done` with the saved message. What was sent is saved,
also when the browser goes away halfway. While nothing is ready, a comment line is sent every few
seconds: a proxy on the way closes a connection that stays silent, and a self-hosted model can
take longer than that to load.
"""

import asyncio
import contextlib
import json
import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from typing import Annotated, Literal

import anyio
from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import delete, func, select

from app.adapters.vector_store import VISIBLE_TO
from app.api.deps import Access, AdminDep, MemberDep, ServicesDep
from app.core.config import VerificationMode
from app.core.errors import fail
from app.db.models import (
    AnswerReport,
    ChatSettings,
    Chunk,
    Citation,
    Conversation,
    Document,
    DocumentVersion,
    Membership,
    Message,
    MessageRole,
    Page,
    Provider,
    ProviderKey,
    ReportReason,
    Role,
    VersionState,
)
from app.ingestion.deletion import ledgered
from app.providers import Capability, ProviderError, judge
from app.providers.gate import check_outside, current_workspace
from app.rag.answering import ConversationNotFound, Delivery, add_question, own_conversation
from app.rag.pipeline import (
    Asker,
    CitedPassage,
    Event,
    Refused,
    Searched,
    SentenceOut,
    Started,
    Stopped,
    Understood,
)
from app.rag.router import Turn
from app.rag.table_sql import sheet_at

router = APIRouter(prefix="/api/workspaces/{workspace_id}/chat", tags=["chat"])

MAX_CONVERSATIONS = 100


# Settings


class ChatSettingsIn(BaseModel):
    provider: Provider | None = None
    model: Annotated[str, StringConstraints(min_length=1, max_length=200)] | None = None
    paid_tier_confirmed: bool = False
    # Used in strict mode: the model that checks every answer, written or spoken. Empty: questions
    # are refused there.
    check_provider: Provider | None = None
    check_model: Annotated[str, StringConstraints(min_length=1, max_length=200)] | None = None
    check_paid_tier_confirmed: bool = False
    retention_days: int = Field(default=90, ge=1, le=3650)
    daily_question_quota: int = Field(default=200, ge=0, le=100_000)


class Choice(BaseModel):
    provider: Provider
    models: list[str]


class ChatSettingsOut(BaseModel):
    provider: Provider | None
    model: str | None
    paid_tier_confirmed: bool
    retention_days: int
    daily_question_quota: int
    choices: list[Choice]
    # Set for the whole instance. The check fields below count in strict mode only.
    verification_mode: VerificationMode
    check_provider: Provider | None
    check_model: str | None
    check_paid_tier_confirmed: bool
    # Only models measured for it.
    check_choices: list[Choice]


class QuotaIn(BaseModel):
    # Empty: the workspace's default.
    daily_question_quota: int | None = Field(default=None, ge=0, le=100_000)


def _language_models(key: ProviderKey) -> list[str]:
    return [m["id"] for m in key.models if Capability.LLM.value in m.get("capabilities", [])]


@router.get("/settings")
async def read_settings(access: AdminDep, services: ServicesDep) -> ChatSettingsOut:
    chosen = await access.session.scalar(select(ChatSettings))
    workspace = await current_workspace(access.session)
    choices, check_choices = [], []
    for key in await access.session.scalars(select(ProviderKey).order_by(ProviderKey.provider)):
        provider = Provider(key.provider)
        try:
            check_outside(workspace, provider)
        except ProviderError:
            continue
        models = _language_models(key)
        if models:
            choices.append(Choice(provider=provider, models=models))
        judges = sorted(judge.measured(provider).intersection(models))
        if judges:
            check_choices.append(Choice(provider=provider, models=judges))
    return ChatSettingsOut(
        provider=chosen.provider if chosen else None,
        model=chosen.model if chosen else None,
        paid_tier_confirmed=bool(chosen and chosen.paid_tier_confirmed),
        retention_days=chosen.retention_days if chosen else 90,
        daily_question_quota=chosen.daily_question_quota if chosen else 200,
        choices=choices,
        verification_mode=services.settings.verification_mode,
        check_provider=chosen.check_provider if chosen else None,
        check_model=chosen.check_model if chosen else None,
        check_paid_tier_confirmed=bool(chosen and chosen.check_paid_tier_confirmed),
        check_choices=check_choices,
    )


async def _usable(access: Access, provider: Provider | None, model: str | None, paid: bool) -> None:
    """Raises unless this workspace may use this language model, or none is chosen."""
    if (provider is None) != (model is None):
        raise fail(422, "invalid_input")
    if provider is None:
        return
    try:
        check_outside(await current_workspace(access.session), provider)
    except ProviderError as error:
        raise fail(403, error.code) from None
    key = await access.session.scalar(
        select(ProviderKey).where(ProviderKey.provider == provider.value)
    )
    if key is None:
        raise fail(409, "no_key")
    if model not in _language_models(key):
        raise fail(422, "model_not_a_language_model")
    if provider is Provider.GEMINI and not paid:
        raise fail(422, "gemini_paid_tier_required")


@router.put("/settings")
async def save_settings(
    body: ChatSettingsIn, access: AdminDep, services: ServicesDep
) -> ChatSettingsOut:
    await _usable(access, body.provider, body.model, body.paid_tier_confirmed)
    await _usable(access, body.check_provider, body.check_model, body.check_paid_tier_confirmed)
    if body.check_provider and body.check_model not in judge.measured(body.check_provider):
        raise fail(422, "model_not_measured")
    chosen = await access.session.scalar(select(ChatSettings))
    if chosen is None:
        chosen = ChatSettings(workspace_id=access.workspace_id)
        access.session.add(chosen)
    chosen.provider = body.provider.value if body.provider else None
    chosen.model = body.model
    chosen.paid_tier_confirmed = body.provider is Provider.GEMINI and body.paid_tier_confirmed
    chosen.check_provider = body.check_provider.value if body.check_provider else None
    chosen.check_model = body.check_model
    chosen.check_paid_tier_confirmed = (
        body.check_provider is Provider.GEMINI and body.check_paid_tier_confirmed
    )
    chosen.retention_days = body.retention_days
    chosen.daily_question_quota = body.daily_question_quota
    await access.session.flush()
    access.audit("chat_settings.saved", chosen.id)
    if chosen.paid_tier_confirmed or chosen.check_paid_tier_confirmed:
        access.audit("chat_settings.gemini_paid_tier_confirmed", chosen.id)
    await access.session.commit()
    return await read_settings(access, services)


@router.put("/quotas/{membership_id}", status_code=204)
async def set_quota(membership_id: uuid.UUID, body: QuotaIn, access: AdminDep) -> None:
    membership = await access.session.scalar(
        select(Membership).where(Membership.id == membership_id)
    )
    if membership is None:
        raise fail(404, "not_found")
    membership.daily_question_quota = body.daily_question_quota
    access.audit("member.quota_changed", membership.user_id)
    await access.session.commit()


# Conversations


class CitationOut(BaseModel):
    id: uuid.UUID | None
    marker: int
    document_id: uuid.UUID | None
    # Empty when the member can no longer open the source.
    title: str | None
    # The sheet of a spreadsheet, hidden with the title.
    sheet: str | None = None
    page_start: int
    page_end: int
    available: bool


class MessageOut(BaseModel):
    id: uuid.UUID
    role: MessageRole
    text: str
    language: str
    refusal: str | None
    stopped: bool
    interrupted: bool
    # On an answer to a follow-up question: the complete question it was made from.
    understood_as: str | None
    reported: bool
    created_at: datetime
    citations: list[CitationOut]


class ConversationOut(BaseModel):
    id: uuid.UUID
    title: str
    updated_at: datetime


class ConversationWithMessages(ConversationOut):
    messages: list[MessageOut]


async def _own_conversation(access: Access, conversation_id: uuid.UUID) -> Conversation:
    try:
        return await own_conversation(access.session, access.user_id, conversation_id)
    except ConversationNotFound:
        raise fail(404, "not_found") from None


async def _open_documents(access: Access, document_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    """The documents among these that this member may open now, with their titles."""
    if not document_ids:
        return {}
    visible = [v.value for v in VISIBLE_TO[access.role]]
    rows = await access.session.execute(
        select(Document.id, Document.title).where(
            Document.id.in_(document_ids),
            Document.deleted_at.is_(None),
            Document.visibility.in_(visible),
        )
    )
    return dict(rows.all())


async def _messages(access: Access, conversation_id: uuid.UUID) -> list[MessageOut]:
    messages = (
        await access.session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at, Message.role.desc())
        )
    ).all()
    ids = [m.id for m in messages]
    citations = (
        (
            await access.session.scalars(
                select(Citation).where(Citation.message_id.in_(ids)).order_by(Citation.marker)
            )
        ).all()
        if ids
        else []
    )
    reported = set(
        (
            await access.session.scalars(
                select(AnswerReport.message_id).where(
                    AnswerReport.message_id.in_(ids), AnswerReport.reporter_id == access.user_id
                )
            )
        ).all()
        if ids
        else []
    )
    titles = await _open_documents(access, {c.document_id for c in citations})
    sheets = await _sheets(access, [c for c in citations if c.document_id in titles])
    by_message: dict[uuid.UUID, list[CitationOut]] = {}
    for c in citations:
        title = titles.get(c.document_id)
        by_message.setdefault(c.message_id, []).append(
            CitationOut(
                id=c.id if title is not None else None,
                marker=c.marker,
                document_id=c.document_id if title is not None else None,
                title=title,
                sheet=sheets.get(c.id),
                page_start=c.page_start,
                page_end=c.page_end,
                available=title is not None,
            )
        )
    return [
        MessageOut(
            id=m.id,
            role=m.role,
            text=m.text,
            language=m.language,
            refusal=m.refusal,
            stopped=m.stopped,
            interrupted=m.interrupted,
            understood_as=m.understood_as,
            reported=m.id in reported,
            created_at=m.created_at,
            citations=by_message.get(m.id, []),
        )
        for m in messages
    ]


@router.get("/conversations")
async def list_conversations(access: MemberDep) -> list[ConversationOut]:
    rows = await access.session.scalars(
        select(Conversation)
        .where(Conversation.user_id == access.user_id)
        .order_by(Conversation.updated_at.desc(), Conversation.id)
        .limit(MAX_CONVERSATIONS)
    )
    return [ConversationOut(id=c.id, title=c.title, updated_at=c.updated_at) for c in rows]


@router.get("/conversations/{conversation_id}")
async def read_conversation(
    conversation_id: uuid.UUID, access: MemberDep
) -> ConversationWithMessages:
    conversation = await _own_conversation(access, conversation_id)
    return ConversationWithMessages(
        id=conversation.id,
        title=conversation.title,
        updated_at=conversation.updated_at,
        messages=await _messages(access, conversation.id),
    )


@router.delete("/conversations/{conversation_id}", status_code=204)
async def delete_conversation(conversation_id: uuid.UUID, access: MemberDep) -> None:
    conversation = await _own_conversation(access, conversation_id)
    await access.session.execute(
        delete(Conversation)
        .where(Conversation.id == conversation.id)
        .execution_options(synchronize_session=False)
    )
    await access.session.commit()


# Asking


class AskIn(BaseModel):
    question: Annotated[str, StringConstraints(min_length=1, max_length=4000)]
    conversation_id: uuid.UUID | None = None
    # The screen's language, for a reply to a question with no letters in it.
    language: Literal["en", "ar"] = "en"


def _sse(kind: str, data: dict) -> str:
    return f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# The frontend's proxy gives up after 30 seconds of silence.
HEARTBEAT_SECONDS = 10.0
# A comment in the event stream: readers skip it.
HEARTBEAT = ": waiting\n\n"


async def _with_waits(events: AsyncIterator[Event]) -> AsyncIterator[Event | None]:
    """The events, with None each time nothing has come for HEARTBEAT_SECONDS.

    One task runs the whole pipeline, because its time limits must start and end in the same
    task. Closing this stops that task and waits until it has cleaned up."""
    queue: asyncio.Queue[Event | None] = asyncio.Queue()

    async def run() -> None:
        try:
            async for event in events:
                queue.put_nowait(event)
        finally:
            await events.aclose()
            queue.put_nowait(None)

    task = asyncio.create_task(run())
    try:
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), HEARTBEAT_SECONDS)
            except TimeoutError:
                yield None
                continue
            if event is None:
                await task  # Raises what the pipeline raised.
                return
            yield event
    finally:
        task.cancel()
        # Shielded: the browser may have gone away, and the pipeline still has to clean up.
        with (
            anyio.CancelScope(shield=True),
            contextlib.suppress(asyncio.CancelledError, Exception),
        ):
            await task


def _cited(passage: CitedPassage) -> dict:
    return {
        "marker": passage.number,
        "document_id": str(passage.document_id),
        "title": passage.title,
        "sheet": passage.sheet,
        "page_start": passage.page_start,
        "page_end": passage.page_end,
    }


@router.post("/messages")
async def ask(body: AskIn, access: MemberDep, services: ServicesDep) -> StreamingResponse:
    question = body.question.strip()
    if not question:
        raise fail(422, "invalid_input")
    asker = Asker(access.workspace_id, access.user_id, access.role, body.language)
    try:
        asked = await add_question(access.session, asker, question, body.conversation_id)
    except ConversationNotFound:
        raise fail(404, "not_found") from None
    return StreamingResponse(
        _answer_stream(services, asker, asked.conversation_id, question, asked.earlier),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no"},
    )


async def _answer_stream(
    services,
    asker: Asker,
    conversation_id: uuid.UUID,
    question: str,
    earlier: Sequence[Turn] = (),
):
    delivery = Delivery(asker, conversation_id)
    saved = False
    events = _with_waits(services.pipeline.answer(asker, question, earlier))
    try:
        yield _sse("conversation", {"id": str(conversation_id)})
        async for event in events:
            if event is None:
                yield HEARTBEAT
                continue
            if isinstance(event, Started):
                yield _sse("started", {"language": event.language})
                continue
            if isinstance(event, Searched):
                continue
            delivery.add(event)
            if isinstance(event, Understood):
                yield _sse("understood", {"text": event.text})
                continue
            if isinstance(event, Refused):
                yield _sse("refusal", {"code": event.code, "text": event.text})
            elif isinstance(event, Stopped):
                yield _sse("stopped", {"text": event.text})
            else:
                passages = event.citations if isinstance(event, SentenceOut) else ()
                citations = [_cited(p) for p in passages]
                yield _sse("sentence", {"text": event.text, "citations": citations})
        message_id = await delivery.save(services.database)
        saved = True
        yield _sse("done", {"message_id": str(message_id)})
    finally:
        # Shielded: when the browser goes away the stream is cancelled, and what was already
        # sent must still be saved.
        with anyio.CancelScope(shield=True):
            await events.aclose()
            if not saved:
                await delivery.save(services.database)


# Citations


class CitationView(BaseModel):
    id: uuid.UUID
    marker: int
    document_id: uuid.UUID
    title: str
    page_start: int
    page_end: int
    passage: str
    page_text: str
    # False when the document has been replaced since: the download gives the newer file.
    current: bool


async def _reported(access: Access, message_id: uuid.UUID) -> bool:
    count = await access.session.scalar(
        select(func.count()).select_from(AnswerReport).where(AnswerReport.message_id == message_id)
    )
    return bool(count)


@router.get("/citations/{citation_id}")
async def open_citation(citation_id: uuid.UUID, access: MemberDep) -> CitationView:
    """The cited page, if the member may still open it. Anything else is not found, so whether
    a document still exists is never revealed."""
    row = (
        await access.session.execute(
            select(Citation, Conversation.user_id)
            .join(Message, Message.id == Citation.message_id)
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(Citation.id == citation_id)
        )
    ).first()
    if row is None:
        raise fail(404, "not_found")
    citation, owner = row
    if owner != access.user_id and not (
        access.role is Role.ADMIN and await _reported(access, citation.message_id)
    ):
        raise fail(404, "not_found")
    titles = await _open_documents(access, {citation.document_id})
    version = await access.session.scalar(
        select(DocumentVersion).where(
            DocumentVersion.id == citation.version_id,
            DocumentVersion.document_id == citation.document_id,
            ~ledgered(DocumentVersion.id),
        )
    )
    chunk = await access.session.scalar(
        select(Chunk).where(Chunk.id == citation.chunk_id, Chunk.version_id == citation.version_id)
    )
    page = await access.session.scalar(
        select(Page.text).where(
            Page.version_id == citation.version_id, Page.page_number == citation.page_start
        )
    )
    # After the document was cut again (app.ingestion.reindex) the passage may be gone, but the
    # cited page is still there.
    passage = chunk.text if chunk else page
    if citation.document_id not in titles or version is None or not passage:
        raise fail(404, "source_unavailable")
    return CitationView(
        id=citation.id,
        marker=citation.marker,
        document_id=citation.document_id,
        title=titles[citation.document_id],
        page_start=citation.page_start,
        page_end=citation.page_end,
        passage=passage,
        page_text=page or passage,
        current=version.state == VersionState.SEARCHABLE.value,
    )


async def _sheets(access: Access, citations: Sequence[Citation]) -> dict[uuid.UUID, str | None]:
    """The sheet each of these citations is in. Only for documents the member may open."""
    versions = {c.version_id for c in citations}
    if not versions:
        return {}
    rows = await access.session.execute(
        select(DocumentVersion.id, DocumentVersion.tables).where(DocumentVersion.id.in_(versions))
    )
    tables = dict(rows.tuples().all())
    return {c.id: sheet_at(tables.get(c.version_id), c.page_start) for c in citations}


# Reports


class ReportIn(BaseModel):
    reason: ReportReason
    note: Annotated[str, StringConstraints(max_length=500)] | None = None


class ReportOut(BaseModel):
    id: uuid.UUID
    message_id: uuid.UUID
    reason: ReportReason
    note: str | None
    created_at: datetime
    reviewed: bool
    question: str | None
    understood_as: str | None
    answer: str
    citations: list[CitationOut]


@router.post("/messages/{message_id}/report", status_code=201)
async def report_answer(message_id: uuid.UUID, body: ReportIn, access: MemberDep) -> None:
    message = await access.session.scalar(
        select(Message)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(
            Message.id == message_id,
            Message.role == MessageRole.ASSISTANT.value,
            Conversation.user_id == access.user_id,
        )
    )
    if message is None:
        raise fail(404, "not_found")
    known = await access.session.scalar(
        select(AnswerReport.id).where(
            AnswerReport.message_id == message.id, AnswerReport.reporter_id == access.user_id
        )
    )
    if known is not None:
        raise fail(409, "already_reported")
    note = body.note.strip() if body.note else None
    report = AnswerReport(
        message_id=message.id, reporter_id=access.user_id, reason=body.reason.value, note=note
    )
    access.session.add(report)
    await access.session.flush()
    access.audit("answer.reported", report.id)
    await access.session.commit()


@router.get("/reports")
async def list_reports(access: AdminDep) -> list[ReportOut]:
    """Reported answers with the question that came before each: those waiting for an admin
    first, then newest first. Who reported it is not shown."""
    reports = (
        await access.session.execute(
            select(AnswerReport, Message)
            .join(Message, Message.id == AnswerReport.message_id)
            .order_by(
                AnswerReport.reviewed_at.is_not(None),
                AnswerReport.created_at.desc(),
                AnswerReport.id,
            )
            .limit(200)
        )
    ).all()
    result = []
    for report, message in reports:
        question = await access.session.scalar(
            select(Message.text)
            .where(
                Message.conversation_id == message.conversation_id,
                Message.role == MessageRole.USER.value,
                Message.created_at <= message.created_at,
            )
            .order_by(Message.created_at.desc())
            .limit(1)
        )
        shown = await _messages_for_report(access, message)
        result.append(
            ReportOut(
                id=report.id,
                message_id=message.id,
                reason=report.reason,
                note=report.note,
                created_at=report.created_at,
                reviewed=report.reviewed_at is not None,
                question=question,
                understood_as=message.understood_as,
                answer=message.text,
                citations=shown,
            )
        )
    return result


class ReviewIn(BaseModel):
    reviewed: bool


@router.put("/reports/{report_id}/review", status_code=204)
async def review_report(report_id: uuid.UUID, body: ReviewIn, access: AdminDep) -> None:
    report = await access.session.scalar(select(AnswerReport).where(AnswerReport.id == report_id))
    if report is None:
        raise fail(404, "not_found")
    if body.reviewed == (report.reviewed_at is not None):
        return
    report.reviewed_at = datetime.now(UTC) if body.reviewed else None
    report.reviewed_by = access.user_id if body.reviewed else None
    access.audit("answer.report_reviewed" if body.reviewed else "answer.report_reopened", report.id)
    await access.session.commit()


async def _messages_for_report(access: Access, message: Message) -> list[CitationOut]:
    citations = (
        await access.session.scalars(
            select(Citation).where(Citation.message_id == message.id).order_by(Citation.marker)
        )
    ).all()
    titles = await _open_documents(access, {c.document_id for c in citations})
    sheets = await _sheets(access, [c for c in citations if c.document_id in titles])
    return [
        CitationOut(
            id=c.id if c.document_id in titles else None,
            marker=c.marker,
            document_id=c.document_id if c.document_id in titles else None,
            title=titles.get(c.document_id),
            sheet=sheets.get(c.id),
            page_start=c.page_start,
            page_end=c.page_end,
            available=c.document_id in titles,
        )
        for c in citations
    ]
