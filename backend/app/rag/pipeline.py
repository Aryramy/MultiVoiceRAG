"""The one answering pipeline, for text and voice.

Order. `VR_VERIFICATION_MODE` decides about step 7 alone; no setting can skip another step:
1. greeting check: a greeting, thanks or goodbye gets a fixed reply, with no search;
2. quota, answer model and data rules. In strict mode also the model that checks answers:
   without one, nothing is answered;
3. the workspace's model says what the question asks for (app.rag.router): the question made
   complete from the member's own earlier ones, its translation when the member may open documents
   in the other language, which documents it is about, and whether it needs all of them. If that
   fails, the question is searched as it was asked;
4. search: dense and keyword, limited to what this member may open, and once more with the
   translation in the documents of its language. First in the documents the question is about,
   then in all. A question that needs whole documents gets them instead, when they are short
   enough, and otherwise more passages of them. A question about the rows of one spreadsheet gets
   the result of a query on all of them (app.rag.table_sql). When no query can be made it is read
   like one that needs the whole document;
5. evidence check: no passage close enough means a refusal, before an answer is written. Not for a
   document given whole or queried: how close its passages are says nothing about a question on
   all of it;
6. generation by the workspace's model, from the passages only. When it finds no answer in the
   documents that step 3 named, steps 4 to 6 are done once more in all documents;
7. strict mode only, the sentence check: citations by code, support by the judge the workspace
   chose. A written answer is checked whole, in one call. Of a spoken one the first sentence is
   checked by itself, so it can be said while the rest is written and checked;
8. output. In standard mode every sentence as the model writes it, with its citations. In strict
   mode the sentences that passed: the first that fails stops the answer.

Any error in search, checking or generation refuses, or stops after what was already sent. The
model is told to use the passages only. Strict mode also checks that it did; standard mode does
not, so a wrong sentence can be sent there.

The caller saves what it delivered. Voice saves only what was played.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from datetime import time as day_start

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.embedding_models import GroundingThresholds
from app.adapters.embeddings import Embedder, current_space
from app.adapters.files import FileStore
from app.adapters.vector_store import Hit, VectorStore, openable
from app.db.models import (
    ChatSettings,
    Chunk,
    Document,
    DocumentVersion,
    Membership,
    Preset,
    Provider,
    Role,
    UsageEvent,
)
from app.db.session import Database, Scope
from app.providers.base import ProviderError
from app.providers.gate import check_outside, current_workspace
from app.rag import evidence, followup, replies, router, table_sql
from app.rag.check import Verdict, citation_problem, citations, only_given, without_marks
from app.rag.evidence import SEARCH_LIMIT
from app.rag.greetings import greeting_kind
from app.rag.grounding import Claim
from app.rag.grounding import Source as Proof
from app.rag.judges import Judge, Judges
from app.rag.language import detect, other
from app.rag.models import AnswerModel, AnswerModels, AnswerRequest
from app.rag.prompt import (
    MAX_LIST_OUTPUT_TOKENS,
    MAX_LIST_SENTENCES,
    MAX_OUTPUT_TOKENS,
    MAX_SENTENCES,
    NO_ANSWER,
    Reading,
    Source,
    system_text,
    table_reading,
    user_text,
)
from app.rag.router import Plan, Turn
from app.rag.search import find, listing, read_whole, spreadsheet
from app.rag.sentences import SentenceBuffer

log = logging.getLogger(__name__)

MAX_QUESTION_CHARS = 2000
DEFAULT_DAILY_QUOTA = 200
# The gate's refusals are about the workspace's rules, not about the provider.
RULE_CODES = {"strict_local_only", "provider_not_allowed"}
# The judge could not be asked, or gave no usable answer.
JUDGE_FAILED = "judge_failed"
# Sentences judged in one call: the first group and the later ones. A caller that is not listed
# is served like text.
WHOLE = (MAX_SENTENCES, MAX_SENTENCES)
TOGETHER = {"voice": (1, 4)}


@dataclass(frozen=True)
class Asker:
    workspace_id: uuid.UUID
    user_id: uuid.UUID
    role: Role
    # For a question with no letters, to choose the reply's language.
    screen_language: str = "en"
    source: str = "text"


@dataclass(frozen=True)
class CitedPassage:
    number: int
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    version_id: uuid.UUID
    page_start: int
    page_end: int
    title: str
    # Of a spreadsheet.
    sheet: str | None = None


# Events, in the order they can come


@dataclass(frozen=True)
class Started:
    language: str


@dataclass(frozen=True)
class Understood:
    """A follow-up question, as the complete question that is searched and answered."""

    text: str


@dataclass(frozen=True)
class Searched:
    """The passages are found and the model is about to be asked. For timing only."""


@dataclass(frozen=True)
class Fixed:
    """A greeting reply. Makes no factual claim."""

    kind: str
    text: str


@dataclass(frozen=True)
class SentenceOut:
    text: str
    citations: tuple[CitedPassage, ...]


@dataclass(frozen=True)
class Refused:
    code: str
    text: str


@dataclass(frozen=True)
class Stopped:
    """After at least one sentence: the rest could not be confirmed, or written."""

    code: str
    text: str


Event = Started | Understood | Searched | Fixed | SentenceOut | Refused | Stopped


@dataclass(frozen=True)
class _Allowed:
    """The question is within the member's quota and the workspace's rules."""

    chosen: ChatSettings
    limits: GroundingThresholds


@dataclass(frozen=True)
class _Ready:
    model: AnswerModel
    request: AnswerRequest
    cited: dict[int, CitedPassage]
    # None in standard mode.
    judge: Judge | None
    together: tuple[int, int]
    # The sentences an answer may have.
    most: int = MAX_SENTENCES
    # Only documents that the router named were read.
    named: bool = False

    @property
    def read(self) -> set[uuid.UUID]:
        return {passage.chunk_id for passage in self.cited.values()}


@dataclass(frozen=True)
class _Table:
    """The result of a query on a spreadsheet the member may open: what the answer model reads, with
    the sheet each text is about."""

    document_id: uuid.UUID
    version_id: uuid.UUID
    texts: tuple[tuple[str, dict], ...]
    # Whether the list was cut (table_sql.Shown).
    more: bool | None


class Pipeline:
    def __init__(
        self,
        database: Database,
        vectors: VectorStore,
        embedder: Embedder,
        answers: AnswerModels,
        judges: Judges | None,
        full_doc_chars: int = 45_000,
        files: FileStore | None = None,
    ) -> None:
        self.database, self.vectors, self.embedder, self.answers = (
            database,
            vectors,
            embedder,
            answers,
        )
        # None: standard mode, no second check.
        self.judges = judges
        self.full_doc_chars = full_doc_chars
        # Where the tables of spreadsheets are. None: they are only read as text.
        self.files = files

    async def answer(
        self, asker: Asker, question: str, earlier: Sequence[Turn] = ()
    ) -> AsyncIterator[Event]:
        """`earlier`: the member's questions before this one in the conversation, oldest first."""
        question = question.strip()
        language = detect(question, asker.screen_language)
        yield Started(language)
        started = time.monotonic()
        if len(question) > MAX_QUESTION_CHARS:
            yield self._refused("question_too_long", language)
            return
        kind = greeting_kind(question)
        if kind is not None:
            yield Fixed(kind, replies.GREETINGS[kind][language])
            return

        allowed = await self._allow(asker, language)
        if isinstance(allowed, Refused):
            log.info("Refused: %s %s", asker.workspace_id, allowed.code)
            yield allowed
            return
        plan = await self._route(asker, allowed, question, earlier, language)
        if plan.complete is not None:
            question = plan.complete
            yield Understood(question)
        table = await self._query(asker, allowed, question, plan) if plan.table else None
        prepared = await self._prepare(asker, allowed, question, language, plan, table)
        if isinstance(prepared, Refused):
            log.info("Refused: %s %s", asker.workspace_id, prepared.code)
            yield prepared
            return

        yield Searched()
        seen: set[uuid.UUID] = set()
        while True:
            sent, outcome, nothing = 0, "answered", False
            stream = self._judged(prepared) if prepared.judge else self._direct(prepared)
            try:
                async for sentence, verdict in stream:
                    if verdict.code == NO_ANSWER:
                        if sent:
                            return
                        outcome, nothing = "model_found_no_answer", True
                        break
                    if not verdict.passed:
                        outcome = verdict.code
                        yield self._stopped(outcome, language, sent)
                        return
                    sent += 1
                    yield SentenceOut(sentence, tuple(prepared.cited[n] for n in verdict.cited))
                    if sent >= prepared.most:
                        return
                if not sent and not nothing:
                    outcome = "empty_answer"
                    yield self._refused("answer_unconfirmed", language)
            except ProviderError as error:
                outcome = error.code
                if sent and prepared.judge is None:
                    yield Stopped(error.code, replies.CUT_OFF[language])
                else:
                    yield self._stopped(error.code, language, sent, provider=True)
            finally:
                await stream.aclose()
                elapsed = int((time.monotonic() - started) * 1000)
                log.info(
                    "Answer: %s sentences=%d outcome=%s ms=%d",
                    asker.workspace_id,
                    sent,
                    outcome,
                    elapsed,
                )
                await self._record(asker, "answer", elapsed, prepared.model.provider)
                if prepared.judge:
                    await self._record(asker, "check", None, prepared.judge.provider)
            if not nothing:
                return
            seen |= prepared.read
            wider = await self._look_further(
                asker, allowed, question, language, plan, prepared, seen
            )
            if wider is None:
                yield self._refused("no_evidence", language)
                return
            plan, prepared = wider

    # Steps

    async def _look_further(
        self,
        asker: Asker,
        allowed: _Allowed,
        question: str,
        language: str,
        plan: Plan,
        before: _Ready,
        seen: set[uuid.UUID],
    ) -> tuple[Plan, _Ready] | None:
        """The documents were chosen from their titles alone, and the choice may be wrong. When they
        do not hold the answer, those that the router named instead are read, and then all, before
        the member is told that it is not there (D144, D146). `seen`: the passages the model was
        given already. None: there is nothing new to read."""
        while True:
            if plan.otherwise:
                plan = replace(plan, documents=plan.otherwise, otherwise=())
            elif before.named and plan.documents:
                plan = replace(plan, documents=(), table=False)
            else:
                return None
            table = await self._query(asker, allowed, question, plan) if plan.table else None
            found = await self._prepare(asker, allowed, question, language, plan, table)
            # Nothing new when these are the only documents: the same question costs again.
            again = isinstance(found, _Ready) and (table is not None or not found.read <= seen)
            log.info("Looked further: %s again=%s", asker.workspace_id, again)
            if again:
                return plan, found

    async def _allow(self, asker: Asker, language: str) -> "_Allowed | Refused":
        async with self.database.session(Scope(asker.workspace_id, asker.user_id)) as session:
            try:
                chosen = await session.scalar(select(ChatSettings))
                if await self._over_quota(session, asker, chosen):
                    return self._refused("quota_reached", language)
            except Exception as error:
                log.error("Quota check failed: %s", type(error).__name__)
                return self._refused("search_failed", language)
            if chosen is None or not chosen.provider or not chosen.model:
                return self._refused("no_answer_model", language)
            limits = self.embedder.thresholds
            if limits is None:
                return self._refused("search_failed", language)
            if await session.scalar(select(Preset.strict)):
                # A preset may raise the platform's thresholds, never lower them. Strict values
                # that are missing for this model mean a refusal, not the normal ones.
                if self.embedder.strict is None:
                    return self._refused("search_failed", language)
                limits = limits.stricter(self.embedder.strict)
            try:
                workspace = await current_workspace(session)
                provider = Provider(chosen.provider)
                check_outside(workspace, provider)
                if provider is Provider.GEMINI and not chosen.paid_tier_confirmed:
                    raise ProviderError("gemini_paid_tier_required")
            except ProviderError:
                return self._refused("model_not_allowed", language)
            if self.judges is None:
                return _Allowed(chosen, limits)
            if not chosen.check_provider or not chosen.check_model:
                code = "no_local_check" if workspace.strict_local_only else "no_check_model"
                return self._refused(code, language)
            try:
                provider = Provider(chosen.check_provider)
                check_outside(workspace, provider)
                if provider is Provider.GEMINI and not chosen.check_paid_tier_confirmed:
                    raise ProviderError("gemini_paid_tier_required")
            except (ProviderError, ValueError):
                return self._refused("check_not_allowed", language)
        return _Allowed(chosen, limits)

    async def _route(
        self,
        asker: Asker,
        allowed: _Allowed,
        question: str,
        earlier: Sequence[Turn],
        language: str,
    ) -> Plan:
        """What the question asks for (app.rag.router). Never fails: without a usable reply it is
        searched as it was asked. A model that cannot be reached is reported when the answer is
        written."""
        if len(question) > followup.MAX_CHARS:
            return Plan()
        started, provider = time.monotonic(), None
        plan, failed = Plan(), None
        try:
            async with self.database.session(Scope(asker.workspace_id, asker.user_id)) as session:
                space = await current_space(session, self.embedder)
                documents = await listing(session, space, asker.role)
                if not documents:
                    return plan
                both = await self.vectors.holds_language(
                    session,
                    workspace_id=asker.workspace_id,
                    role=asker.role,
                    space=space,
                    language=other(language),
                )
                model = await self.answers.model(session, allowed.chosen)
                await session.commit()
            provider = model.provider
            turns = router.usable(earlier)
            shown = router.listed(documents, turns)
            reply = await model.rewrite(
                router.system_text(language, both, any(d.sheets for d in shown.values())),
                router.user_text(question, turns, shown),
            )
            plan = router.read(reply, question, turns, shown, language, both)
        except Exception as error:
            failed = error.code if isinstance(error, ProviderError) else type(error).__name__
        elapsed = int((time.monotonic() - started) * 1000)
        log.info(
            "Route: %s whole=%s table=%s documents=%d completed=%s translated=%s error=%s ms=%d",
            asker.workspace_id,
            plan.whole,
            plan.table,
            len(plan.documents),
            plan.complete is not None,
            plan.translated is not None,
            failed,
            elapsed,
        )
        if provider is not None:
            await self._record(asker, "route", elapsed, provider)
        return plan

    async def _query(
        self, asker: Asker, allowed: _Allowed, question: str, plan: Plan
    ) -> _Table | None:
        """The rows that answer the question (app.rag.table_sql). None, for whatever reason: the
        document is read as text instead. The model may mend a query that failed, once."""
        started, provider, tries = time.monotonic(), None, 0
        outcome, result, failed = "not_one_spreadsheet", None, None
        try:
            while tries < table_sql.TRIES:
                async with self.database.session(
                    Scope(asker.workspace_id, asker.user_id)
                ) as session:
                    space = await current_space(session, self.embedder)
                    found = await spreadsheet(session, space, asker.role, plan.documents)
                    if found is None or self.files is None:
                        break
                    model = await self.answers.model(session, allowed.chosen)
                    await session.commit()
                asked = table_sql.user_text(question, found.sheets, failed)
                if asked is None:
                    outcome = "too_wide"
                    break
                provider, tries = model.provider, tries + 1
                sql = table_sql.read(await model.query(table_sql.SYSTEM, asked))
                try:
                    statement = table_sql.checked(sql, [s["table"] for s in found.sheets])
                    # The model took its time. The member's rights may have changed since.
                    async with self.database.session(
                        Scope(asker.workspace_id, asker.user_id)
                    ) as session:
                        now = await spreadsheet(session, space, asker.role, (found.document_id,))
                        await session.commit()
                    if now is None or now.version_id != found.version_id:
                        outcome = "no_longer_there"
                        break
                    rows = await table_sql.run(
                        self.files.tables_path(found.storage_key), found.sheets, statement
                    )
                except table_sql.Rejected as error:
                    outcome = error.code
                    if not error.again:
                        break
                    failed = (sql, error.detail)
                    continue
                outcome = "answered"
                result = _Table(
                    found.document_id,
                    found.version_id,
                    *table_sql.texts(statement, rows, found.sheets),
                )
                break
        except table_sql.Rejected as error:
            outcome = error.code
        except Exception as error:
            outcome = error.code if isinstance(error, ProviderError) else type(error).__name__
        elapsed = int((time.monotonic() - started) * 1000)
        # Never the query: it repeats the question.
        log.info("Table: %s outcome=%s tries=%d ms=%d", asker.workspace_id, outcome, tries, elapsed)
        if provider is not None:
            await self._record(asker, "table", elapsed, provider)
        return result

    async def _prepare(
        self,
        asker: Asker,
        allowed: _Allowed,
        question: str,
        language: str,
        plan: Plan,
        table: _Table | None = None,
    ) -> "_Ready | Refused":
        chosen, limits = allowed.chosen, allowed.limits
        async with self.database.session(Scope(asker.workspace_id, asker.user_id)) as session:
            texts: list[str] | None = None
            try:
                if table is not None:
                    passages, texts = await self._table_passages(session, asker, table)
                    reading = table_reading(table.more)
                if not texts:
                    passages, reading = await self._read(session, asker, limits, question, plan)
                    texts = [chunk.text for _, chunk in passages]
            except Exception as error:
                log.error("Search failed: %s", type(error).__name__)
                return self._refused("search_failed", language)
            if not passages:
                return self._refused("no_evidence", language)

            titles = dict(
                (
                    await session.execute(
                        select(Document.id, Document.title).where(
                            Document.id.in_({document_id for document_id, _ in passages})
                        )
                    )
                ).all()
            )
            sheets = dict(
                (
                    await session.execute(
                        select(DocumentVersion.id, DocumentVersion.tables).where(
                            DocumentVersion.id.in_({chunk.version_id for _, chunk in passages})
                        )
                    )
                ).all()
            )
            sources, cited = [], {}
            for number, ((document_id, chunk), text) in enumerate(
                zip(passages, texts, strict=True), start=1
            ):
                title = titles.get(document_id, "")
                sheet = table_sql.sheet_at(sheets.get(chunk.version_id), chunk.page_start)
                sources.append(Source(number, title, chunk.page_start, text, sheet))
                cited[number] = CitedPassage(
                    number,
                    chunk.id,
                    document_id,
                    chunk.version_id,
                    chunk.page_start,
                    chunk.page_end,
                    title,
                    sheet,
                )
            try:
                model = await self.answers.model(session, chosen)
            except ProviderError as error:
                code = "model_not_allowed" if error.code in RULE_CODES else "generation_failed"
                return self._refused(code, language)
            try:
                judge = await self.judges.judge(session, chosen) if self.judges else None
            except ProviderError as error:
                code = "check_not_allowed" if error.code in RULE_CODES else "check_unavailable"
                return self._refused(code, language)
            # No transaction stays open while the model writes.
            await session.commit()
        # Nobody wants twenty sentences read out, and the judge takes eight at a time.
        listing = reading not in (Reading.FOUND, Reading.PART)
        long = listing and judge is None and asker.source != "voice"
        most = MAX_LIST_SENTENCES if long else MAX_SENTENCES
        request = AnswerRequest(
            system_text(language, reading, most),
            user_text(question, sources),
            question,
            language,
            tuple(sources),
            MAX_LIST_OUTPUT_TOKENS if long else MAX_OUTPUT_TOKENS,
        )
        named = {document_id for document_id, _ in passages} <= set(plan.documents)
        together = TOGETHER.get(asker.source, WHOLE)
        return _Ready(model, request, cited, judge, together, most, named)

    async def _table_passages(
        self, session: AsyncSession, asker: Asker, table: _Table
    ) -> tuple[list[tuple[uuid.UUID, Chunk]], list[str]]:
        """What the texts of a result cite: the first passage of each sheet. Nothing when the member
        could not open one of them, also when that changed while the query ran."""
        space = await current_space(session, self.embedder)
        passages, texts = [], []
        for text, sheet in table.texts:
            chunk = await session.scalar(
                select(Chunk)
                .join(DocumentVersion, DocumentVersion.id == Chunk.version_id)
                .join(Document, Document.id == DocumentVersion.document_id)
                .where(
                    *openable(space, asker.role),
                    Chunk.version_id == table.version_id,
                    Chunk.page_start.between(sheet["first_page"], sheet["last_page"]),
                )
                .order_by(Chunk.page_start, Chunk.ordinal)
                .limit(1)
            )
            if chunk is None:
                return [], []
            passages.append((table.document_id, chunk))
            texts.append(text)
        return passages, texts

    async def _read(
        self,
        session: AsyncSession,
        asker: Asker,
        limits: GroundingThresholds,
        question: str,
        plan: Plan,
    ) -> tuple[list[tuple[uuid.UUID, Chunk]], Reading]:
        """The passages for the answer, each with its document. None: there is no evidence."""
        if plan.whole:
            space = await current_space(session, self.embedder)
            whole = await read_whole(
                session, space, asker.role, plan.documents, self.full_doc_chars
            )
            if whole is not None:
                return whole.passages, Reading.WHOLE if whole.complete else Reading.PART
            found = await self._search(
                session, asker, limits, question, plan, plan.documents, evidence.MAX_WIDE
            )
            if found:
                return found, Reading.PART
        elif plan.documents:
            found = await self._search(session, asker, limits, question, plan, plan.documents)
            if found:
                return found, Reading.FOUND
        # Every document: also when the ones the router named hold nothing.
        return await self._search(session, asker, limits, question, plan), Reading.FOUND

    async def _search(
        self,
        session: AsyncSession,
        asker: Asker,
        limits: GroundingThresholds,
        question: str,
        plan: Plan,
        documents: Sequence[uuid.UUID] = (),
        most: int = evidence.MAX_PASSAGES,
    ) -> list[tuple[uuid.UUID, Chunk]]:
        """The passages that count as evidence, at most `most`."""

        async def look(text: str, translated: bool) -> list[Hit]:
            return await find(
                session,
                self.vectors,
                self.embedder,
                workspace_id=asker.workspace_id,
                role=asker.role,
                question=text,
                limit=max(SEARCH_LIMIT, most),
                translated=translated,
                documents=documents,
            )

        hits = await look(question, False)
        more = (await look(plan.translated, True), plan.translated) if plan.translated else None
        chosen = evidence.select(hits, question, limits, translated=more, most=most)
        return [(e.hit.document_id, e.hit.chunk) for e in chosen]

    async def _direct(self, prepared: _Ready) -> AsyncIterator[tuple[str, Verdict]]:
        """Standard mode: each sentence as soon as the model has written it. A citation of a passage
        that was not given is taken out, because it points nowhere."""
        async with aclosing(self._sentences(prepared)) as sentences:
            async for sentence in sentences:
                if NO_ANSWER in sentence:
                    yield "", Verdict(False, NO_ANSWER)
                    return
                if text := only_given(sentence, prepared.cited):
                    yield text, Verdict(True, None, tuple(citations(text)))

    async def _judged(self, prepared: _Ready) -> AsyncIterator[tuple[str, Verdict]]:
        """Each sentence with the judge's verdict, in order. A group is judged while the model
        writes the next one, and the last group is what is left when it stops."""
        groups: asyncio.Queue[asyncio.Task | Verdict | Exception | None] = asyncio.Queue()
        judging: list[asyncio.Task] = []

        async def write() -> None:
            done: list[str] = []
            group: list[str] = []
            end: Verdict | Exception | None = None

            def hand_in() -> None:
                if group:
                    asked = self._judge_group(prepared, list(group), " ".join(done))
                    judging.append(asyncio.create_task(asked))
                    groups.put_nowait(judging[-1])
                    done.extend(without_marks(s) for s in group)
                    group.clear()

            stream = self._sentences(prepared)
            try:
                async for sentence in stream:
                    if NO_ANSWER in sentence:
                        end = Verdict(False, NO_ANSWER)
                        break
                    group.append(sentence)
                    if len(group) == prepared.together[bool(done)]:
                        hand_in()
                    if len(done) + len(group) >= MAX_SENTENCES:
                        break
            except Exception as error:
                # What was written before it is still judged and sent.
                end = error
            finally:
                await stream.aclose()
            hand_in()
            groups.put_nowait(end)

        writer = asyncio.create_task(write())
        try:
            while isinstance(group := await groups.get(), asyncio.Task):
                for checked in await group:
                    yield checked
            if isinstance(group, Exception):
                raise group
            if group is not None:
                yield "", group
        finally:
            for task in (writer, *judging):
                task.cancel()
            await asyncio.gather(writer, *judging, return_exceptions=True)

    async def _judge_group(
        self, prepared: _Ready, sentences: list[str], before: str
    ) -> list[tuple[str, Verdict]]:
        """The sentences up to the first that fails, that one included."""
        claims, end = [], []
        for sentence in sentences:
            cited, text = tuple(citations(sentence)), without_marks(sentence)
            code = citation_problem(cited, text, prepared.cited)
            if code is not None:
                end = [(sentence, Verdict(False, code, cited))]
                break
            claims.append(Claim(text, cited))
        if not claims:
            return end
        needed = {n for claim in claims for n in claim.cited}
        sources = [
            Proof(s.number, s.title, s.text) for s in prepared.request.sources if s.number in needed
        ]
        try:
            results = await prepared.judge.judge(claims, sources, before)
        except Exception as error:
            code = error.code if isinstance(error, ProviderError) else type(error).__name__
            log.error("Judge failed: %s", code)
            return [(sentences[0], Verdict(False, JUDGE_FAILED))]
        found = []
        for sentence, claim, result in zip(sentences, claims, results, strict=False):
            code = None if result.passed else f"judge_{result.problem}"
            found.append((sentence, Verdict(result.passed, code, claim.cited)))
            if not result.passed:
                return found
        return found + end

    async def _sentences(self, prepared: _Ready) -> AsyncIterator[str]:
        buffer = SentenceBuffer()
        pieces = prepared.model.stream(prepared.request)
        try:
            async for piece in pieces:
                for sentence in buffer.feed(piece):
                    yield sentence
            for sentence in buffer.flush():
                yield sentence
        finally:
            await pieces.aclose()

    async def _over_quota(
        self, session: AsyncSession, asker: Asker, chosen: ChatSettings | None
    ) -> bool:
        """Counts this question first, so two at once cannot both take the last place."""
        personal = await session.scalar(
            select(Membership.daily_question_quota).where(Membership.user_id == asker.user_id)
        )
        limit = (
            personal
            if personal is not None
            else (chosen.daily_question_quota if chosen else DEFAULT_DAILY_QUOTA)
        )
        session.add(UsageEvent(user_id=asker.user_id, kind="question"))
        await session.flush()
        since = datetime.combine(datetime.now(UTC).date(), day_start(), tzinfo=UTC)
        asked = await session.scalar(
            select(func.count())
            .select_from(UsageEvent)
            .where(
                UsageEvent.user_id == asker.user_id,
                UsageEvent.kind == "question",
                UsageEvent.created_at >= since,
            )
        )
        await session.commit()
        return asked > limit

    async def _record(
        self, asker: Asker, kind: str, latency_ms: int | None, provider: str | None
    ) -> None:
        try:
            async with self.database.session(Scope(asker.workspace_id, asker.user_id)) as session:
                session.add(
                    UsageEvent(
                        user_id=asker.user_id,
                        kind=kind,
                        latency_ms=latency_ms,
                        provider=provider,
                    )
                )
                await session.commit()
        except Exception as error:
            log.error("Usage not recorded: %s", type(error).__name__)

    # Replies

    @staticmethod
    def _refused(code: str, language: str) -> Refused:
        return Refused(code, replies.refusal(code, language))

    @staticmethod
    def _stopped(code: str, language: str, sent: int, provider: bool = False) -> Event:
        if sent:
            return Stopped(code, replies.STOPPED[language])
        if code == JUDGE_FAILED:
            return Pipeline._refused("check_unavailable", language)
        if not provider:
            return Pipeline._refused("answer_unconfirmed", language)
        # What an admin can put right has its own text.
        known = code in replies.PROVIDER_CODES
        return Pipeline._refused(code if known else "generation_failed", language)
