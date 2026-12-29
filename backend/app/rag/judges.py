"""Who judges an answer in strict mode: the model a workspace has chosen for it.
`VR_ANSWER_BACKEND` picks the simulated judge or the workspace's model; the pipeline never checks
which one it has. In standard mode (`VR_VERIFICATION_MODE`) there is no judge.
"""

import json
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AnswerBackend, Settings, VerificationMode
from app.core.crypto import SecretBox
from app.core.safe_http import SafeClient
from app.db.models import ChatSettings, Provider
from app.providers import judge
from app.providers.gate import Permit, stored_key_permit
from app.rag.grounding import SCHEMA, SYSTEM, Claim, Result, Source, read, spelled, user_text

# The JSON and quotes of a whole answer, and low thinking.
MAX_OUTPUT_TOKENS = 6000


class Judge(Protocol):
    provider: str

    async def judge(self, claims: list[Claim], sources: list[Source], context: str) -> list[Result]:
        """One result for each claim. Raises ProviderError."""


class Judges(Protocol):
    async def judge(self, session: AsyncSession, chosen: ChatSettings) -> Judge:
        """The workspace's chosen judge, through the provider gate. Raises ProviderError."""


class ProviderJudge:
    def __init__(self, client: SafeClient, permit: Permit, model: str, seconds: float) -> None:
        self.client, self.permit, self.model, self.seconds = client, permit, model, seconds
        self.provider = permit.provider.value

    async def judge(self, claims: list[Claim], sources: list[Source], context: str) -> list[Result]:
        task = judge.JudgeTask(
            model=self.model,
            system=SYSTEM,
            user=user_text(claims, sources, context),
            schema=SCHEMA,
            max_output_tokens=MAX_OUTPUT_TOKENS,
            seconds=self.seconds,
        )
        return read(await judge.ask(self.client, self.permit, task), claims, sources)


class ProviderJudges:
    def __init__(self, box: SecretBox, client: SafeClient, settings: Settings) -> None:
        self.box, self.client, self.settings = box, client, settings

    async def judge(self, session: AsyncSession, chosen: ChatSettings) -> Judge:
        # Through the gate on every question, so a change of privacy setting applies at once.
        permit = await stored_key_permit(session, self.box, Provider(chosen.check_provider))
        return ProviderJudge(self.client, permit, chosen.check_model, self.settings.check_seconds)


class SimulatedJudge:
    """Supports a sentence only if a cited passage holds it word for word, as the simulated writer
    leaves it. Calls nobody."""

    provider = "simulated"

    async def judge(self, claims: list[Claim], sources: list[Source], context: str) -> list[Result]:
        held = {s.number: spelled(s.text) for s in sources}
        rows = []
        for number, claim in enumerate(claims, start=1):
            text = claim.text.rstrip(".!?؟۔")
            found = [n for n in claim.cited if spelled(text) in held[n]]
            quotes = [text] if found else []
            verdict = "supported" if found else "not_stated"
            rows.append({"sentence": number, "quotes": quotes, "verdict": verdict})
        return read(json.dumps({"results": rows}), claims, sources)


class SimulatedJudges:
    async def judge(self, session: AsyncSession, chosen: ChatSettings) -> Judge:
        return SimulatedJudge()


def build_judges(settings: Settings, box: SecretBox, client: SafeClient) -> Judges | None:
    """None in standard mode: answers are sent without a second check."""
    if settings.verification_mode is VerificationMode.STANDARD:
        return None
    if settings.answer_backend is AnswerBackend.PROVIDER:
        return ProviderJudges(box, client, settings)
    return SimulatedJudges()
