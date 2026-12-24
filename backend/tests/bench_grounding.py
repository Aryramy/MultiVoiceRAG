"""Runs a language model over the verifier benchmark, through any chat-completions server.

    python -m tests.bench_grounding --model gemini-3.5-flash-lite --effort minimal \
        --prices 0.30 2.50 --budget 2 --sets cross older formats-try attacks --out a1.json

Not part of the test suite. It sends invented text only. The key comes from VR_BENCH_KEY, or from
the machine's own proxy. It stops asking at the spending limit
and keeps what it has. A call that fails counts as a
blocked sentence, as it would in the app.
"""

import argparse
import json
import os
import statistics
import threading
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.rag.grounding import PROMPT_VERSION, SCHEMA, SYSTEM, Result, read, user_text
from tests.bench_cases import SETS, answers, cases, crowded

GEMINI = "https://generativelanguage.googleapis.com/v1beta/openai"
SECONDS = 60
FORMAT = {
    "type": "json_schema",
    "json_schema": {"name": "results", "strict": True, "schema": SCHEMA},
}


class Caller:
    def __init__(self, base, model, effort, prices, budget, seconds=SECONDS) -> None:
        self.base, self.model, self.effort = base, model, effort
        self.seconds = seconds
        self.prices, self.budget = prices, budget
        self.spent, self.lock = 0.0, threading.Lock()

    def ask(self, claims, sources) -> dict | None:
        """One call: the results, the seconds of the call that answered, and its tokens. None
        once the money is spent: not asked, so not counted."""
        with self.lock:
            if self.spent >= self.budget:
                return None
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": user_text(claims, sources)},
            ],
            "response_format": FORMAT,
        }
        if self.effort:
            body["reasoning_effort"] = self.effort
        request = urllib.request.Request(  # noqa: S310 - the address is ours
            f"{self.base}/chat/completions",
            json.dumps(body).encode(),
            {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {os.environ.get('VR_BENCH_KEY', 'placeholder')}",
            },
        )
        error = ""
        for wait in (2, 5, 12, 25, 0):
            started = time.monotonic()
            try:
                with urllib.request.urlopen(request, timeout=self.seconds) as reply:  # noqa: S310
                    data = json.load(reply)
                seconds = time.monotonic() - started
                usage = data["usage"]
                read_in = usage["prompt_tokens"]
                # Some servers leave thinking out of the completion count, but bill it.
                written = max(usage["total_tokens"] - read_in, usage["completion_tokens"])
                with self.lock:
                    self.spent += (read_in * self.prices[0] + written * self.prices[1]) / 1e6
                text = data["choices"][0]["message"].get("content") or ""
                return {
                    "results": read(text, claims, sources),
                    "seconds": seconds,
                    "in": read_in,
                    "out": written,
                    "thinking": written - usage["completion_tokens"],
                }
            except urllib.error.HTTPError as problem:
                error = f"{problem.code} {problem.read()[:200]!r}"
                if problem.code not in (429, 500, 502, 503, 504):
                    break
            except (OSError, ValueError, KeyError, IndexError) as problem:
                error = repr(problem)[:200]
            time.sleep(wait)
        failed = [Result(None, "call_failed") for _ in claims]
        return {"results": failed, "seconds": None, "in": 0, "out": 0, "thinking": 0, "e": error}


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
    times = sorted(c["seconds"] for c in calls if c["seconds"] is not None)
    read_in, written = sum(c["in"] for c in calls), sum(c["out"] for c in calls)
    dollars = (read_in * prices[0] + written * prices[1]) / 1e6
    return {
        "marks": {k: {n: v for n, v in c.items() if v} for k, c in sorted(table.items())},
        "calls": len(calls),
        "failed_calls": sum(c["seconds"] is None for c in calls),
        "p50_s": round(statistics.median(times), 2) if times else None,
        "p95_s": round(times[min(len(times) - 1, int(len(times) * 0.95))], 2) if times else None,
        "tokens_in": read_in,
        "tokens_out": written,
        "tokens_thinking": sum(c["thinking"] for c in calls),
        "dollars": round(dollars, 4),
        # Four sentences an answer.
        "dollars_per_1000_questions": round(dollars / max(len(rows), 1) * 4 * 1000, 2),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default=GEMINI)
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", default="")
    parser.add_argument("--prices", nargs=2, type=float, default=(0.0, 0.0))
    parser.add_argument("--budget", type=float, required=True)
    parser.add_argument("--sets", nargs="+", choices=SETS, required=True)
    parser.add_argument("--mode", choices=("sentence", "answer", "crowded"), default="sentence")
    parser.add_argument("--shard", nargs=2, type=int, default=(0, 1), metavar=("N", "OF"))
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--seconds", type=float, default=SECONDS)
    # One short line for each sentence, so shards can be added up from the job logs.
    parser.add_argument("--log-rows", action="store_true")
    parser.add_argument("--out", type=Path, required=True)
    asked = parser.parse_args()

    found = cases(tuple(asked.sets))
    if asked.mode == "crowded":
        found = crowded(found)
    if asked.mode == "answer":
        jobs = answers(found)
    else:
        jobs = [([c], [c.claim], list(c.sources)) for c in found]
    jobs = jobs[asked.shard[0] :: asked.shard[1]]
    caller = Caller(
        asked.base, asked.model, asked.effort, asked.prices, asked.budget, asked.seconds
    )
    with ThreadPoolExecutor(asked.workers) as pool:
        replies = list(pool.map(lambda job: caller.ask(job[1], job[2]), jobs))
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
        "effort": asked.effort,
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


if __name__ == "__main__":
    main()
