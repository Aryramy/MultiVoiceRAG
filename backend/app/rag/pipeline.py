"""The one answering pipeline, for text and voice.

Order, with no step that a setting can skip:
1. greeting check: a greeting, thanks or goodbye gets a fixed reply, with no search;
2. quota, answer model and data rules;
3. search: dense and keyword, limited to what this member may open;
4. evidence check: no passage close enough means a refusal, before any model is asked;
5. generation by the workspace's model, from the passages only;
6. sentence check of every sentence as it completes;
7. output of the sentences that passed. The first that fails stops the answer.

Any error in search, checking or generation refuses, or stops after what was already sent. The
model's own knowledge is never used: a sentence must be backed by a passage of this request.

The caller saves what it delivered. Voice saves only what was played.
"""

import logging
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from datetime import time as day_start

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.embedding_models import GroundingThresholds
from app.adapters.embeddings import Embedder
from app.adapters.vector_store import VectorStore
from app.adapters.verifier_models import VerifierThresholds
from app.adapters.verifiers import Verifier
from app.db.models import ChatSettings, Document, Membership, Preset, Provider, Role, UsageEvent
from app.db.session import Database, Scope
from app.providers.base import ProviderError
from app.providers.gate import check_outside, current_workspace
from app.rag import evidence, replies
from app.rag.check import Passage, check_sentence
from app.rag.greetings import greeting_kind
from app.rag.language import detect
from app.rag.models import AnswerModel, AnswerModels, AnswerRequest
from app.rag.prompt import MAX_SENTENCES, NO_ANSWER, Source, system_text, user_text
from app.rag.search import find
from app.rag.sentences import SentenceBuffer

log = logging.getLogger(__name__)

MAX_QUESTION_CHARS = 2000
DEFAULT_DAILY_QUOTA = 200
# The gate's refusals are about the workspace's rules, not about the provider.
RULE_CODES = {"strict_local_only", "provider_not_allowed"}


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


# Events, in the order they can come


@dataclass(frozen=True)
class Started:
    language: str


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
    """After at least one sentence: the rest could not be confirmed."""

    code: str
    text: str


Event = Started | Searched | Fixed | SentenceOut | Refused | Stopped


@dataclass(frozen=True)
class _Ready:
    model: AnswerModel
    request: AnswerRequest
    passages: dict[int, Passage]
    cited: dict[int, CitedPassage]
    limits: GroundingThresholds
    proof: VerifierThresholds


class Pipeline:
    def __init__(
        self,
        database: Database,
        vectors: VectorStore,
        embedder: Embedder,
        answers: AnswerModels,
        verifier: Verifier,
    ) -> None:
        self.database, self.vectors, self.embedder, self.answers = (
            database,
            vectors,
            embedder,
            answers,
        )
        self.verifier = verifier

    async def answer(self, asker: Asker, question: str) -> AsyncIterator[Event]:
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

        prepared = await self._prepare(asker, question, language)
        if isinstance(prepared, Refused):
            log.info("Refused: %s %s", asker.workspace_id, prepared.code)
            yield prepared
            return

        yield Searched()
        sent, outcome = 0, "answered"
        stream = self._sentences(prepared)
        try:
            async for sentence in stream:
                if NO_ANSWER in sentence:
                    if not sent:
                        outcome = "model_found_no_answer"
                        yield self._refused("no_evidence", language)
                    return
                try:
                    verdict = await check_sentence(
                        sentence,
                        prepared.passages,
                        self.embedder,
                        prepared.limits,
                        self.verifier,
                        prepared.proof,
                    )
                except Exception as error:
                    log.error("Sentence check failed: %s", type(error).__name__)
                    verdict = None
                if verdict is None or not verdict.passed:
                    outcome = verdict.code if verdict else "check_failed"
                    yield self._stopped(outcome, language, sent)
                    return
                sent += 1
                yield SentenceOut(sentence, tuple(prepared.cited[n] for n in verdict.cited))
                if sent >= MAX_SENTENCES:
                    return
            if not sent:
                outcome = "empty_answer"
                yield self._refused("answer_unconfirmed", language)
        except ProviderError as error:
            outcome = error.code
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

    # Steps

    async def _prepare(self, asker: Asker, question: str, language: str) -> "_Ready | Refused":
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
            limits, proof = self.embedder.thresholds, self.verifier.thresholds
            if limits is None or proof is None:
                return self._refused("search_failed", language)
            if await session.scalar(select(Preset.strict)):
                # A preset may raise the platform's thresholds, never lower them. Strict values
                # that are missing for this model mean a refusal, not the normal ones.
                if self.embedder.strict is None or self.verifier.strict is None:
                    return self._refused("search_failed", language)
                limits = limits.stricter(self.embedder.strict)
                proof = proof.stricter(self.verifier.strict)
            try:
                provider = Provider(chosen.provider)
                check_outside(await current_workspace(session), provider)
                if provider is Provider.GEMINI and not chosen.paid_tier_confirmed:
                    raise ProviderError("gemini_paid_tier_required")
            except ProviderError:
                return self._refused("model_not_allowed", language)

            try:
                hits = await find(
                    session,
                    self.vectors,
                    self.embedder,
                    workspace_id=asker.workspace_id,
                    role=asker.role,
                    question=question,
                )
            except Exception as error:
                log.error("Search failed: %s", type(error).__name__)
                return self._refused("search_failed", language)
            chosen_hits = evidence.select(hits, question, limits)
            if not chosen_hits:
                return self._refused("no_evidence", language)

            titles = dict(
                (
                    await session.execute(
                        select(Document.id, Document.title).where(
                            Document.id.in_({e.hit.document_id for e in chosen_hits})
                        )
                    )
                ).all()
            )
            sources, passages, cited = [], {}, {}
            for number, found in enumerate(chosen_hits, start=1):
                chunk = found.hit.chunk
                title = titles.get(found.hit.document_id, "")
                sources.append(Source(number, title, chunk.page_start, chunk.text))
                passages[number] = Passage(number, chunk.text, found.hit.vector)
                cited[number] = CitedPassage(
                    number,
                    chunk.id,
                    found.hit.document_id,
                    chunk.version_id,
                    chunk.page_start,
                    chunk.page_end,
                    title,
                )
            try:
                model = await self.answers.model(session, chosen)
            except ProviderError as error:
                code = "model_not_allowed" if error.code in RULE_CODES else "generation_failed"
                return self._refused(code, language)
            # No transaction stays open while the model writes.
            await session.commit()
        request = AnswerRequest(
            system_text(language), user_text(question, sources), question, language, tuple(sources)
        )
        return _Ready(model, request, passages, cited, limits, proof)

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
        return Pipeline._refused(
            "generation_failed" if provider else "answer_unconfirmed", language
        )
