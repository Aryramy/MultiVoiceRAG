"""Who writes the answer. `VR_ANSWER_BACKEND` picks the simulated writer or the workspace's model;
the pipeline never checks which one it has.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AnswerBackend, Settings
from app.core.crypto import SecretBox
from app.core.safe_http import SafeClient
from app.db.models import ChatSettings, Provider
from app.providers import chat
from app.providers.gate import Permit, stored_key_permit
from app.rag.evidence import content_words, coverage
from app.rag.followup import MAX_OUTPUT_TOKENS as REWRITE_TOKENS
from app.rag.prompt import MAX_OUTPUT_TOKENS, NO_ANSWER, Source
from app.rag.sentences import TERMINATORS, split
from app.rag.table_sql import MAX_OUTPUT_TOKENS as SQL_TOKENS


@dataclass(frozen=True)
class AnswerRequest:
    system: str
    user: str
    question: str
    language: str
    sources: tuple[Source, ...]
    max_output_tokens: int = MAX_OUTPUT_TOKENS


class AnswerModel(Protocol):
    provider: str

    def stream(self, request: AnswerRequest) -> AsyncIterator[str]:
        """The answer's text as it arrives. Raises ProviderError."""

    async def rewrite(self, system: str, user: str) -> str:
        """The short call before the search (app.rag.router). Raises ProviderError."""

    async def query(self, system: str, user: str) -> str:
        """The call that writes a query on a table (app.rag.table_sql). Raises ProviderError."""


class AnswerModels(Protocol):
    async def model(self, session: AsyncSession, chosen: ChatSettings) -> AnswerModel:
        """The workspace's chosen model, through the provider gate. Raises ProviderError."""


class ProviderAnswerModel:
    def __init__(self, client: SafeClient, permit: Permit, model: str, settings: Settings) -> None:
        self.client, self.permit, self.model, self.settings = client, permit, model, settings
        self.provider = permit.provider.value

    async def stream(self, request: AnswerRequest) -> AsyncIterator[str]:
        task = chat.ChatTask(
            model=self.model,
            system=request.system,
            user=request.user,
            max_output_tokens=request.max_output_tokens,
            seconds=self.settings.answer_seconds,
            idle_seconds=self.settings.answer_idle_seconds,
        )
        async for piece in chat.stream_text(self.client, self.permit, task):
            yield piece

    async def rewrite(self, system: str, user: str) -> str:
        return await self._short(system, user, REWRITE_TOKENS, self.settings.rewrite_seconds)

    async def query(self, system: str, user: str) -> str:
        return await self._short(system, user, SQL_TOKENS, self.settings.table_sql_seconds)

    async def _short(self, system: str, user: str, tokens: int, seconds: float) -> str:
        task = chat.ChatTask(self.model, system, user, tokens, seconds, seconds)
        return "".join([piece async for piece in chat.stream_text(self.client, self.permit, task)])


class ProviderAnswerModels:
    def __init__(self, box: SecretBox, client: SafeClient, settings: Settings) -> None:
        self.box, self.client, self.settings = box, client, settings

    async def model(self, session: AsyncSession, chosen: ChatSettings) -> AnswerModel:
        # Through the gate on every question, so a change of privacy setting applies at once.
        permit = await stored_key_permit(session, self.box, Provider(chosen.provider))
        return ProviderAnswerModel(self.client, permit, chosen.model, self.settings)


def _cite(sentence: str, number: int) -> str:
    """The sentence with its passage number before the final full stop."""
    end = len(sentence)
    while end > 0 and sentence[end - 1] in TERMINATORS:
        end -= 1
    return f"{sentence[:end]} [{number}]{sentence[end:] or '.'}"


class SimulatedAnswerModel:
    """Copies the passage sentences that share the most words with the question, with their
    citations. Calls nobody and invents nothing; it cannot translate."""

    provider = "simulated"

    async def stream(self, request: AnswerRequest) -> AsyncIterator[str]:
        asked = content_words(request.question)
        chosen = []
        for source in request.sources[:2]:
            scored = [(coverage(asked, s), s) for s in split(source.text)]
            best = max(scored, default=(0.0, ""), key=lambda pair: pair[0])
            if best[0] > 0:
                chosen.append(_cite(best[1], source.number))
        if not chosen:
            yield NO_ANSWER
            return
        text = " ".join(dict.fromkeys(chosen))
        for start in range(0, len(text), 24):
            yield text[start : start + 24]

    async def rewrite(self, system: str, user: str) -> str:
        """Nothing usable, so the question is searched as it was asked."""
        return ""

    async def query(self, system: str, user: str) -> str:
        return ""


class SimulatedAnswerModels:
    def __init__(self) -> None:
        self.writer = SimulatedAnswerModel()

    async def model(self, session: AsyncSession, chosen: ChatSettings) -> AnswerModel:
        return self.writer


def build_answer_models(settings: Settings, box: SecretBox, client: SafeClient) -> AnswerModels:
    if settings.answer_backend is AnswerBackend.PROVIDER:
        return ProviderAnswerModels(box, client, settings)
    return SimulatedAnswerModels()
