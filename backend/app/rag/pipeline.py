"""The one answering pipeline, for text and voice.

Order, with no step that a setting can skip:
1. greeting check: a greeting, thanks or goodbye gets a fixed reply, with no search;
2. quota, answer model and data rules;
3. for a follow-up question: the workspace's model makes it complete from the member's own earlier
   questions (app.rag.followup). If that fails, the question is used as it was asked. When the
   member may open documents in the other language, it also translates any question for them
   (app.rag.translate);
4. search: dense and keyword, limited to what this member may open, and once more with the
   translation in the documents of its language;
5. evidence check: no passage close enough means a refusal, before an answer is written;
6. generation by the workspace's model, from the passages only;
7. sentence check of every sentence as it completes. For a written answer the workspace may have
   chosen a language model as the judge instead: it then checks up to four sentences at a time;
8. output of the sentences that passed. The first that fails stops the answer.

Any error in search, checking or generation refuses, or stops after what was already sent. The
model's own knowledge is never used: a sentence must be backed by a passage of this request.

The caller saves what it delivered. Voice saves only what was played.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from datetime import time as day_start

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.embedding_models import GroundingThresholds
from app.adapters.embeddings import Embedder, current_space
from app.adapters.vector_store import VectorStore
from app.adapters.verifier_models import VerifierThresholds
from app.adapters.verifiers import Verifier
from app.db.models import ChatSettings, Document, Membership, Preset, Provider, Role, UsageEvent
from app.db.session import Database, Scope
from app.providers.base import ProviderError
from app.providers.gate import check_outside, current_workspace
from app.rag import evidence, followup, replies, translate
from app.rag.check import WORD, Passage, Verdict, check_sentence, citations, without_marks
from app.rag.greetings import greeting_kind
from app.rag.grounding import Claim
from app.rag.grounding import Source as Proof
from app.rag.judges import JUDGED_TOGETHER, Judge, Judges
from app.rag.language import detect, other
from app.rag.models import AnswerModel, AnswerModels, AnswerRequest
from app.rag.prompt import MAX_SENTENCES, NO_ANSWER, Source, system_text, user_text
from app.rag.search import find
from app.rag.sentences import SentenceBuffer

log = logging.getLogger(__name__)

MAX_QUESTION_CHARS = 2000
DEFAULT_DAILY_QUOTA = 200
# The gate's refusals are about the workspace's rules, not about the provider.
RULE_CODES = {"strict_local_only", "provider_not_allowed"}
# The judge could not be asked, or gave no usable answer.
JUDGE_FAILED = "judge_failed"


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
    """After at least one sentence: the rest could not be confirmed."""

    code: str
    text: str


Event = Started | Understood | Searched | Fixed | SentenceOut | Refused | Stopped


@dataclass(frozen=True)
class _Allowed:
    """The question is within the member's quota and the workspace's rules."""

    chosen: ChatSettings
    limits: GroundingThresholds
    proof: VerifierThresholds
    judged: bool


@dataclass(frozen=True)
class _Ready:
    model: AnswerModel
    request: AnswerRequest
    passages: dict[int, Passage]
    cited: dict[int, CitedPassage]
    limits: GroundingThresholds
    proof: VerifierThresholds
    # Checks a written answer in place of the local check, when the workspace chose one.
    judge: Judge | None = None


class Pipeline:
    def __init__(
        self,
        database: Database,
        vectors: VectorStore,
        embedder: Embedder,
        answers: AnswerModels,
        verifier: Verifier,
        judges: Judges | None = None,
    ) -> None:
        self.database, self.vectors, self.embedder, self.answers = (
            database,
            vectors,
            embedder,
            answers,
        )
        self.verifier, self.judges = verifier, judges

    async def answer(
        self, asker: Asker, question: str, earlier: Sequence[str] = ()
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

        prepared = await self._allow(asker, language)
        if isinstance(prepared, _Allowed):
            complete, translated = await self._reword(
                asker, prepared, question, list(earlier), language
            )
            if complete is not None:
                question = complete
                yield Understood(complete)
            prepared = await self._prepare(asker, prepared, question, language, translated)
        if isinstance(prepared, Refused):
            log.info("Refused: %s %s", asker.workspace_id, prepared.code)
            yield prepared
            return

        yield Searched()
        sent, outcome = 0, "answered"
        stream = self._one_by_one(prepared) if prepared.judge is None else self._judged(prepared)
        try:
            async for sentence, verdict in stream:
                if verdict.code == NO_ANSWER:
                    if not sent:
                        outcome = "model_found_no_answer"
                        yield self._refused("no_evidence", language)
                    return
                if not verdict.passed:
                    outcome = verdict.code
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
            if prepared.judge is not None:
                await self._record(asker, "check", None, prepared.judge.provider)

    # Steps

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
            judged = asker.source == "text" and chosen.check_provider is not None
            if judged:
                try:
                    provider = Provider(chosen.check_provider)
                    check_outside(await current_workspace(session), provider)
                    if provider is Provider.GEMINI and not chosen.check_paid_tier_confirmed:
                        raise ProviderError("gemini_paid_tier_required")
                except (ProviderError, ValueError):
                    return self._refused("check_not_allowed", language)
        return _Allowed(chosen, limits, proof, judged)

    async def _reword(
        self, asker: Asker, allowed: _Allowed, question: str, earlier: list[str], language: str
    ) -> tuple[str | None, str | None]:
        """A follow-up question made complete, or None to use it as it was asked, and the question
        in the other language, or None to search without it. Never fails: a model that cannot be
        reached is reported when the answer is written."""
        earlier = followup.usable(earlier)
        if len(question) > followup.MAX_CHARS:
            return None, None
        started, provider = time.monotonic(), None
        complete = translated = failed = None
        try:
            async with self.database.session(Scope(asker.workspace_id, asker.user_id)) as session:
                both = await self.vectors.holds_language(
                    session,
                    workspace_id=asker.workspace_id,
                    role=asker.role,
                    space=await current_space(session, self.embedder),
                    language=other(language),
                )
                if not earlier and not both:
                    return None, None
                model = await self.answers.model(session, allowed.chosen)
                await session.commit()
            provider = model.provider
            if earlier:
                reply = await model.rewrite(
                    followup.system_text(language, both), followup.user_text(question, earlier)
                )
                if both:
                    complete, translated = translate.both(reply, question, earlier, language)
                else:
                    complete = followup.accepted(reply, question, earlier, language)
            else:
                reply = await model.rewrite(
                    translate.system_text(language), translate.user_text(question)
                )
                translated = translate.accepted(reply, question, language)
        except Exception as error:
            failed = error.code if isinstance(error, ProviderError) else type(error).__name__
        elapsed = int((time.monotonic() - started) * 1000)
        log.info(
            "%s: %s completed=%s translated=%s error=%s ms=%d",
            "Follow-up" if earlier else "Translation",
            asker.workspace_id,
            complete is not None,
            translated is not None,
            failed,
            elapsed,
        )
        if provider is not None:
            await self._record(asker, "follow_up" if earlier else "translate", elapsed, provider)
        return complete, translated

    async def _prepare(
        self,
        asker: Asker,
        allowed: _Allowed,
        question: str,
        language: str,
        translated: str | None = None,
    ) -> "_Ready | Refused":
        chosen, limits = allowed.chosen, allowed.limits
        async with self.database.session(Scope(asker.workspace_id, asker.user_id)) as session:
            try:
                hits = await find(
                    session,
                    self.vectors,
                    self.embedder,
                    workspace_id=asker.workspace_id,
                    role=asker.role,
                    question=question,
                )
                more = None
                if translated is not None:
                    found = await find(
                        session,
                        self.vectors,
                        self.embedder,
                        workspace_id=asker.workspace_id,
                        role=asker.role,
                        question=translated,
                        translated=True,
                    )
                    more = (found, translated)
            except Exception as error:
                log.error("Search failed: %s", type(error).__name__)
                return self._refused("search_failed", language)
            chosen_hits = evidence.select(hits, question, limits, translated=more)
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
            judge = None
            if allowed.judged:
                # Never the local check instead: the admin chose this one.
                try:
                    if self.judges is None:
                        raise ProviderError("check_not_available")
                    judge = await self.judges.judge(session, chosen)
                except ProviderError as error:
                    ruled = error.code in RULE_CODES
                    return self._refused(
                        "check_not_allowed" if ruled else "check_unavailable", language
                    )
            # No transaction stays open while the model writes.
            await session.commit()
        request = AnswerRequest(
            system_text(language), user_text(question, sources), question, language, tuple(sources)
        )
        return _Ready(model, request, passages, cited, limits, allowed.proof, judge)

    async def _one_by_one(self, prepared: _Ready) -> AsyncIterator[tuple[str, Verdict]]:
        """Each sentence with the local check's verdict, as it completes."""
        stream = self._sentences(prepared)
        try:
            async for sentence in stream:
                if NO_ANSWER in sentence:
                    yield sentence, Verdict(False, NO_ANSWER)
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
                    verdict = Verdict(False, "check_failed")
                yield sentence, verdict
        finally:
            await stream.aclose()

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
                    if len(group) == JUDGED_TOGETHER:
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
            code = None
            if not cited:
                code = "no_citation"
            elif any(n not in prepared.passages for n in cited):
                code = "unknown_citation"
            elif not WORD.search(text):
                code = "empty_sentence"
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
        return Pipeline._refused(
            "generation_failed" if provider else "answer_unconfirmed", language
        )
