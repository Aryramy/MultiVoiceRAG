"""What did the model write before the check stopped it? For evaluation on the laptop only.

The app never saves or logs a rejected sentence, and nothing here changes that: this file is not
part of the app, and the app has no setting for it. It is run by hand:

    python -m tests.answer_diagnostics serve <policy.txt> <answers.jsonl>

`serve` runs the API and saves a model's whole answer, but only when every passage given to the
model is word for word from the made-up policy named on the command line. Any other question is
answered as usual and leaves no trace. The answer is still checked and stopped as in the app.
"""

import json
import logging
import sys
from pathlib import Path

from app.rag.sentences import split


def _flat(text: str) -> str:
    return " ".join(text.split())


def _append(file: str, row: dict) -> None:
    with Path(file).open("a", encoding="utf-8") as out:
        out.write(json.dumps(row, ensure_ascii=False) + "\n")


def serve(policy_file: str, answers_file: str) -> None:
    import uvicorn

    from app.core.config import Settings
    from app.rag import pipeline

    if Settings().hosted:
        raise SystemExit("Never on a hosted instance")
    policy, original = _flat(Path(policy_file).read_text("utf-8")), pipeline.Pipeline._sentences

    async def recording(self, prepared):
        if not all(_flat(p.text) in policy for p in prepared.request.sources):
            async for sentence in original(self, prepared):
                yield sentence
            return
        pieces = prepared.model.stream(prepared.request)
        try:
            answer = "".join([piece async for piece in pieces])
        finally:
            await pieces.aclose()
        row = {
            "provider": prepared.model.provider,
            "question": prepared.request.question,
            "answer": answer,
            "passages": [[p.number, p.text] for p in prepared.request.sources],
        }
        _append(answers_file, row)
        for sentence in split(answer):
            yield sentence

    pipeline.Pipeline._sentences = recording
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    uvicorn.run("app.main:create_app", factory=True, host="127.0.0.1", port=8100)


if __name__ == "__main__":
    if sys.argv[1] != "serve":
        raise SystemExit(__doc__)
    serve(*sys.argv[2:4])
