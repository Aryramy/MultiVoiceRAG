# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-31
- **Supertonic 3 as an optional local speaking model is on the branch `feat/supertonic-tts`, pull request 36 open, not merged (D141, F065).** Off by default; `VR_TTS_PROVIDER=supertonic` offers it as "Built-in voice" in each workspace's voice settings, beside the providers, for local instances only. A saved provider keeps speaking until the admin changes it. No migration, no change to the voice worker
- **Answers keep digits, and sources are listed once for each page: branch `answer-figures-and-sources`, on top of `feat/supertonic-tts`, not pushed (D143, D144).** Prompt `answer-10`; a wrong choice of the router no longer ends in a refusal. A follow-up question without a subject stays with the document of the last answer (D145, D146)
- Three fixes after the user's test with OpenAI and OpenRouter (F060, F061) are merged: pull request 35, `main` is `d4559ad`:
  - each speaking model offers and accepts only its own voices; where the provider publishes none, the name is optional (D137)
  - the answer model is told "there are more" only of a list the app cut (D138, prompt `answer-8`)
  - provider errors say what to do, and the log has the HTTP status and the provider's words without key or text (D139)
  - a list from a table is asked for with its values, since OpenAI gave names without prices (D140, prompts `answer-9` and `table-2`). The user saw the prices afterwards (F064)
- v1.2, Excel and CSV (D135, F054), is merged: pull request 34, `main` is `7430351`, its checks are green. 4 of 4 live questions were right on the laptop (F058). By voice 4 of 6 were answered; one found no answer, one met the speech limit (F059)
- v1.1 pull request 1 (router, whole documents; D133, D134) is merged: pull request 33. Its live check found one incomplete list and one wrong Arabic count (F053)
- v1 answers in standard mode (D132, pull request 32). No second model checks the sentences, so a wrong one can be sent. Strict mode is built and waits for v2: `VR_VERIFICATION_MODE=strict`
- **Workspaces with `strict_local_only` send nothing outside, in both modes** (F048, `test_standard_mode.py`). In standard mode a model on their own server may answer them; in strict mode they are refused, because no local model has met the marks (F046)
- Last full run: `answer-figures-and-sources` (`94155a3`) on the laptop, 2026-12-31, on SQLite only: 1,386 passed, 42 skipped, none failed. `feat/supertonic-tts` before it: 1,376 passed, 42 skipped. Lint clean. The API started with the default speaker, with Supertonic, and refused to start without the model's files. This includes the choice in the voice settings; the website's checks passed too. **PostgreSQL not run for `answer-figures-and-sources`**: the checks on GitHub do that after a push
- **Phase 7 (deployment) is on hold** until the user starts it
- **Rule:** `AGENTS.md`, open source only

## The numbers of strict mode
In `ARCHITECTURE.md`, section 9. In short, with `gemini-3.8-flash` (low) as the judge. **Standard mode, the v1 default, has not been measured:**

| | Result |
|---|---|
| False sentences let through | 0 of 833 |
| Attacks let through | 0 of 48 |
| True sentences blocked | 1 of 674 |
| Live chat, English and Arabic | 6 of 6 right |
| Live voice | Arabic 6 of 6; English 3 of 6 with a synthetic voice, heard correctly with the user's own (F050) |
| Time to the first spoken answer | typical 9.8 s, 17.4 s at 95%, accepted (D130) |

## Not tested
- The second look before a refusal, in the app with a real model (D144). `tests.router_calls` is a paid run and opens the database: ask first
- Supertonic with more than one voice session at a time (F065). The user heard it in the app and found it good
- With a real provider: the new error messages, a list that was cut, a model without published voices. Why OpenRouter refused to speak at first is not known (F061)
- Excel and CSV beyond four live questions on an invented workbook (F058): how often the query is right, questions on a CSV file, a mended query, more than 100 matches, voice. Real workbooks from Excel or LibreOffice (the tests make theirs with `openpyxl`). A large file on the laptop: 240 CSV rows took 104 s to become searchable
- The router beyond six live questions: how often it is not used or chooses wrongly, long documents, voice
- Standard mode beyond its tests and one live question: how often it is wrong, planted instructions, Arabic, real voice and its delay
- The cause of the answer that stopped after one sentence (F052): it did not repeat
- English voice beyond the user's own few questions: other speakers and accents
- Tables in a PDF in the live app (the live check used a text file)
- No native Arabic reader has checked the labels or the new Arabic refusals; Arabic voice stays "beta"
- Real Arabic documents with tables; tables in scanned pages; a real Word file with paragraph cutting
- The client role in a browser; phone width of the chat, documents, assistant and operator pages
- From 5C: a noisy room, loudspeaker echo, push-to-talk with a real voice, OpenAI and OpenRouter speech, other browsers, real phones, restrictive networks

## Waiting on the user
- The worktree `zen-engelbart-55427e` belongs to a session that waits for an answer; leave it alone
- Remove the OpenAI key from the Default cloud environment, and the Gemini key
- Phase 7: the server vendor, which costs money, a lawyer for the terms and privacy wording, and their written sign-off of the remaining risk of false sentences (`TASKS.md`)

## Next Exact Task
1. Pull request 36 (`feat/supertonic-tts`): read its checks; the user merges. Then ask about pushing `answer-figures-and-sources`. No push, merge or Auto-fix without their word
2. A task of its own, plan first: Gemini's speech limits are too low for voice at the user's tier (F059)

Do not tune the judge, the voice delay or the search

## Know before starting
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project; use 3100 and 8100 and build the frontend with `VR_API_URL` set (B008). The worker then needs `VR_VOICE_API_URL=http://127.0.0.1:8100`
- To run the app with real models, start the API on 8100 with `VR_ANSWER_BACKEND`, `VR_SPEECH_BACKEND` = `provider`, `VR_OCR_BACKEND` = `vision`, `VR_EMBEDDING_BACKEND` = `local`, `VR_WEB_ORIGINS` = `["http://127.0.0.1:3100"]`, `VR_EMBEDDING_THREADS` = `4`. `VR_VERIFICATION_MODE` can stay unset (`standard`). Start the voice worker after the API with the same settings, LiveKit as in `CLAUDE.md`, and the website with `npm.cmd --prefix frontend run start -- --port 3100` and `VR_API_URL` = `http://127.0.0.1:8100` (built already). They were started from a Claude session and may stop with it. Only for Ollama also: `.tools\ollama-https\bridge.py` running, `SSL_CERT_FILE` = `.tools\ollama-https\bridge-cert.crt`, `VR_ALLOW_PRIVATE_ENDPOINTS` = `true`, `VR_ANSWER_SECONDS` = `300`, `VR_ANSWER_IDLE_SECONDS` = `180`
- The laptop runs `answer-figures-and-sources`: migration `0012`, website built for 8100
- Supertonic: the package is in the laptop's `.venv` (`pip check` names its missing `soundfile`, which is not needed, D141). Its model is in `.cache/supertonic3` in the user's home folder, so `VR_SUPERTONIC_MODEL_DIR` must point there. Tests with the real model: `VR_SPEECH_MODEL_TEST` = that folder, `-m local_speech`
- Key lists saved before D137 need "Test again" once before the voice settings can be changed, Gemini's too
- The invented workbook and CSV file are made by `backend/tests/tabular_set.py`; no spreadsheet is committed
- Check on GitHub that a pull request is merged before building on it
- The local branch `notes-after-pr33` holds an older version of these notes, never pushed. Its F054 is about the time limit of the checks (F055 here)
- `var/` holds an operator, a workspace and three saved keys. Do not delete it. The last backup is from just before migration 0012 on 2026-12-29 (`VoiceRAG-backups` in the user's home folder), outside the project and without the secret files. The keys in a backup need `var/dev-secrets.json` to be readable
- `reindex` needs the API stopped and `VR_EMBEDDING_BACKEND=local`; without that setting it uses the simulated search model
- `rag-eval` runs on pull requests that touch its files, or started by hand on a branch; not on a push. The search model alone may run on the laptop with the user's approval and the API stopped (memory)
- `bench_grounding --workspace` is a paid run with the workspace's saved key: ask first
- `npm run build` writes to the folder the laptop's website runs from: rebuild only when restarting it
- Do not retune against the held-out part. The questions and false sentences of `passage_set.py` have been seen now, so a new decision needs new sentences
- The backend suite takes 3 to 10 minutes on the laptop in four or five parallel parts, each with its own `--basetemp`; 10 with the app running beside it, 21 in one part. Always name the test files: `pytest` without a path skips the settings in `backend/pyproject.toml` and fails by the hundred
- A Gemini key saved before 5A needs "Test" once, to list transcription models (D088)
- The real room test needs `VR_LIVEKIT_SERVER` set to the server's full path, and ports 7880 and 7882 free
- A red `benchmark` on speed alone is most likely the runner's CPU, AMD or not (D079, D122): rerun the job
- The 1,000-page test runs with a Qdrant server in GitHub Actions (D122)
