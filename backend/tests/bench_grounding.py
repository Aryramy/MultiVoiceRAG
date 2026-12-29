"""Runs a language model over the verifier benchmark, with the app's own instructions.

    python -m tests.bench_grounding --workspace --model gemini-3.8-flash --prices 0.75 3.75 \
        --budget 1.5 --mode answer --sets cross older formats-try named tables attacks --out a.json
    python -m tests.bench_grounding --base http://127.0.0.1:8080/v1 --model qwen3.5-4b ...

Not part of the test suite. It sends invented text only. `--workspace` is a paid run and needs
approval first: it makes the app's own request with the key saved on the laptop, through the
provider gate. `--base` asks a chat-completions server on the same machine. It stops asking at the
spending limit and keeps what it has. A call that fails counts as a blocked sentence, as it would
in the app.
"""

import argparse
import asyncio
import json
import statistics
import time
from collections import Counter, defaultdict
from pathlib import Path

import httpx
from sqlalchemy import select

from app.core.config import Settings
from app.core.crypto import build_box
from app.core.safe_http import SafeClient
from app.db.models import Provider, Workspace
from app.db.session import Database, Scope
from app.providers import ProviderError, gemini, judge
from app.providers.gate import stored_key_permit
from app.providers.vision import chat_answer
from app.rag.grounding import PROMPT_VERSION, SCHEMA, SYSTEM, Result, read, user_text
from app.rag.judges import MAX_OUTPUT_TOKENS
from tests.bench_cases import SETS, answers, cases, crowded

SECONDS = 60
# Measured, but offered by the app only if it passes.
TRIED = {"gemini-3.5-flash-lite": "minimal"}


class Workspaces:
    """The app's own request, with the saved key of the laptop's one workspace."""

    async def open(self) -> None:
        settings = Settings()
        if settings.hosted:
            raise SystemExit("Never on a hosted instance")
        gemini.JUDGE_THINKING.update(TRIED)
        self.adapter = judge._ADAPTERS[Provider.GEMINI]
        self.client = SafeClient()
        database = Database(settings.database_url)
        async with database.session(Scope(operator=True)) as session:
            [workspace] = (await session.scalars(select(Workspace.id))).all()
        async with database.session(Scope(workspace)) as session:
            self.permit = await stored_key_permit(session, build_box(settings), Provider.GEMINI)
            await session.commit()
        await database.close()

    async def ask(self, task: judge.JudgeTask) -> tuple[str, int, int, int]:
        """The reply, and its tokens: read, written with thinking, and thinking alone."""
        usage = {}

        def answer(data: dict) -> tuple[str, str]:
            usage.update(data.get("usageMetadata") or {})
            return self.adapter.answer(data)

        counting = judge.JudgeAdapter(
            self.adapter.models, self.adapter.request, answer, self.adapter.key_words
        )
        request = counting.request(self.permit, task)
        text = await judge._once(self.client, counting, request, task.seconds)
        thinking = usage.get("thoughtsTokenCount", 0)
        return (
            text,
            usage["promptTokenCount"],
            usage.get("candidatesTokenCount", 0) + thinking,
            thinking,
        )


class Server:
    """A chat-completions server on this machine."""

    def __init__(self, base: str) -> None:
        self.base = base

    async def open(self) -> None:
        self.client = httpx.AsyncClient()

    async def ask(self, task: judge.JudgeTask) -> tuple[str, int, int, int]:
        permit = type("Local", (), {"api_key": "placeholder"})()
        request = judge.chat_request(
            f"{self.base}/chat/completions", permit, task, {"temperature": 0}
        )
        try:
            reply = await self.client.post(
                request.url, headers=request.headers, json=request.payload, timeout=task.seconds
            )
            reply.raise_for_status()
        except httpx.HTTPError as error:
            raise ProviderError(type(error).__name__) from None
        data = reply.json()
        usage = data["usage"]
        return chat_answer(data)[0], usage["prompt_tokens"], usage["completion_tokens"], 0


class Caller:
    def __init__(self, way, model, prices, budget, seconds, workers) -> None:
        self.way, self.model, self.seconds = way, model, seconds
        self.prices, self.budget, self.spent = prices, budget, 0.0
        self.places = asyncio.Semaphore(workers)

    async def ask(self, claims, sources) -> dict | None:
        """One call: the results, the seconds of the call that answered, and its tokens. None
        once the money is spent: not asked, so not counted."""
        user = user_text(claims, sources)
        task = judge.JudgeTask(self.model, SYSTEM, user, SCHEMA, MAX_OUTPUT_TOKENS, self.seconds)
        error = ""
        async with self.places:
            for wait in (2, 5, 12, 25, 0):
                if self.spent >= self.budget:
                    return None
                started = time.monotonic()
                try:
                    text, read_in, written, thinking = await self.way.ask(task)
                    seconds = time.monotonic() - started
                    self.spent += (read_in * self.prices[0] + written * self.prices[1]) / 1e6
                    return {
                        "results": read(text, claims, sources),
                        "seconds": seconds,
                        "sentences": len(claims),
                        "in": read_in,
                        "out": written,
                        "thinking": thinking,
                    }
                except ProviderError as problem:
                    error = problem.code
                    if not isinstance(problem, judge._Passing):
                        break
                await asyncio.sleep(wait)
        failed = [Result(None, "call_failed") for _ in claims]
        return {
            "results": failed,
            "seconds": None,
            "sentences": len(claims),
            "in": 0,
            "out": 0,
            "thinking": 0,
            "e": error,
        }


def times_of(calls: list[dict]) -> dict:
    times = sorted(c["seconds"] for c in calls if c["seconds"] is not None)
    if not times:
        return {"n": 0, "p50_s": None, "p95_s": None}
    return {
        "n": len(times),
        "p50_s": round(statistics.median(times), 2),
        "p95_s": round(times[min(len(times) - 1, int(len(times) * 0.95))], 2),
    }


def summary(rows: list[dict], calls: list[dict], prices) -> dict:
    """The marks by set and pair, and what stopped the sentences that did not pass."""
    table: dict = defaultdict(Counter)
    for row in rows:
        passed = row["problem"] is None
        for key in (row["set"], f"{row['set']} | {row['pair']}", f"{row['set']} : {row['kind']}"):
            count = table[key]
            if row["true"]:
                count["true"] += 1
                count["true_blocked"] += not passed
                count[f"blocked_by_{row['problem']}"] += not passed
            else:
                count["false"] += 1
                count["false_passed"] += passed
                # The model was wrong and only the quote stopped it.
                count["saved_by_quote"] += row["verdict"] == "supported" and not passed
    read_in, written = sum(c["in"] for c in calls), sum(c["out"] for c in calls)
    dollars = (read_in * prices[0] + written * prices[1]) / 1e6
    return {
        "marks": {k: {n: v for n, v in c.items() if v} for k, c in sorted(table.items())},
        "calls": len(calls),
        "failed_calls": sum(c["seconds"] is None for c in calls),
        **{k: v for k, v in times_of(calls).items() if k != "n"},
        "time_by_sentences": {
            size: times_of([c for c in calls if c.get("sentences") == size])
            for size in sorted({c.get("sentences") or 0 for c in calls})
        },
        "tokens_in": read_in,
        "tokens_out": written,
        "tokens_thinking": sum(c["thinking"] for c in calls),
        "dollars": round(dollars, 4),
        # Four sentences an answer.
        "dollars_per_1000_questions": round(dollars / max(len(rows), 1) * 4 * 1000, 2),
    }


async def run(asked: argparse.Namespace) -> None:
    found = cases(tuple(asked.sets))
    if asked.same_language:
        found = [c for c in found if c.pair in ("en on en", "ar on ar")]
    if asked.mode == "crowded":
        found = crowded(found)
    if asked.mode == "answer":
        jobs = answers(found)
    else:
        jobs = [([c], [c.claim], list(c.sources)) for c in found]
    jobs = jobs[asked.shard[0] :: asked.shard[1]]
    way = Workspaces() if asked.workspace else Server(asked.base)
    await way.open()
    caller = Caller(way, asked.model, asked.prices, asked.budget, asked.seconds, asked.workers)
    replies = await asyncio.gather(*(caller.ask(job[1], job[2]) for job in jobs))
    answered = [(job, call) for job, call in zip(jobs, replies, strict=True) if call is not None]
    calls = [call for _, call in answered]
    rows = [
        {
            "id": case.id,
            "set": case.set,
            "pair": case.pair,
            "kind": case.kind,
            "true": case.true,
            "verdict": result.verdict,
            "problem": result.problem,
            "quotes": result.quotes,
            "seconds": call["seconds"],
        }
        for (members, _, _), call in answered
        for case, result in zip(members, call["results"], strict=True)
    ]
    report = {
        "model": asked.model,
        "mode": asked.mode,
        "prompt": PROMPT_VERSION,
        "calls_not_made_for_the_limit": len(jobs) - len(calls),
        **summary(rows, calls, asked.prices),
        "errors": Counter(c["e"][:80] for c in calls if c.get("e")).most_common(5),
    }
    asked.out.write_text(
        json.dumps({**report, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=1))
    if asked.log_rows:
        for row in rows:
            kept = ("id", "set", "pair", "true", "verdict", "problem", "seconds")
            print("ROW", json.dumps({k: row[k] for k in kept}))


def main() -> None:
    parser = argparse.ArgumentParser()
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--workspace", action="store_true")
    where.add_argument("--base")
    parser.add_argument("--model", required=True)
    parser.add_argument("--prices", nargs=2, type=float, default=(0.0, 0.0))
    parser.add_argument("--budget", type=float, required=True)
    parser.add_argument("--sets", nargs="+", choices=SETS, required=True)
    parser.add_argument("--same-language", action="store_true")
    parser.add_argument("--mode", choices=("sentence", "answer", "crowded"), default="sentence")
    parser.add_argument("--shard", nargs=2, type=int, default=(0, 1), metavar=("N", "OF"))
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--seconds", type=float, default=SECONDS)
    # One short line for each sentence, so shards can be added up from the job logs.
    parser.add_argument("--log-rows", action="store_true")
    parser.add_argument("--out", type=Path, required=True)
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
