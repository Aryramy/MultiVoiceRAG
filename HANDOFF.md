# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-30
- **v1.2, Excel and CSV (D135, F054), is built on the branch `v1-2-tabular-sql`, as pull request 34, not merged.** A question on the rows of one spreadsheet is answered by one checked, read-only `SELECT` on all rows, written by the workspace's own answer model. Tested with scripted replies, and **4 of 4 live questions were right on the laptop**, each from a query, in 6.5 to 14.3 s (F058). By voice 4 of 6 were answered; one found no answer, one met the speech limit (F059)
- Answers from a table no longer speak of "matching rows" (D136, prompt `answer-7`). After that change the 10 test files that use the prompt or the answering code passed on the laptop (377 passed, 1 skipped); not the whole suite, and no real model yet
- v1.1 pull request 1 (router, whole documents; D133, D134) is merged: pull request 33, `main` is `a3d5069`. Its live check found one incomplete list and one wrong Arabic count (F053)
- The backend checks on `main` were cancelled at 15 minutes (F055). The branch raises the limit to 25
- v1 answers in standard mode (D132, pull request 32). No second model checks the sentences, so a wrong one can be sent. Strict mode is built and waits for v2: `VR_VERIFICATION_MODE=strict`
- Milestones 1 and 3 are merged (pull requests 28 and 29); Milestone 2 (Docling) is dropped (F047, D129)
- Milestone 4 removed the old local check (D131), and brought the question limit back to 200 a day, in the laptop's workspace too. The default was always 200
- **Workspaces with `strict_local_only` send nothing outside, in both modes** (F048, `test_standard_mode.py`). In standard mode a model on their own server may answer them; in strict mode they are refused, because no local model has met the marks (F046)
- Last full run: in a cloud container on 2026-12-29, on SQLite and PostgreSQL: 1,600 passed, 1 failed, 28 skipped (LiveKit, real models). The one failure, the order of the fields of `Plan`, was fixed, and the 19 test files around the router, pipeline and files then passed on both databases (870 passed, 5 skipped); the whole suite was not run once more. Lint clean; frontend lint, types, tests and build pass. Not run on the laptop. The checks of pull request 34 were green at `ad8b4f4`, as the user reported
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
- Excel and CSV beyond four live questions on an invented workbook (F058): how often the query is right, questions on a CSV file, a mended query, more than 100 matches, voice. Real workbooks from Excel or LibreOffice (the tests make theirs with `openpyxl`). A large file on the laptop: 240 CSV rows took 104 s to become searchable
- The router beyond six live questions: how often it is not used or chooses wrongly, long documents, voice
- Why one list came out incomplete (F053)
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
See one list from a table with a real model and prompt `answer-7`, if the user approves the paid question. Then the user decides about pushing the local commits (F058, F059, D136) and about merging pull request 34. Until then, stop. Do not tune the judge, the voice delay or the search

## Know before starting
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project; use 3100 and 8100 and build the frontend with `VR_API_URL` set (B008). The worker then needs `VR_VOICE_API_URL=http://127.0.0.1:8100`
- To run the app with real models, start the API on 8100 with `VR_ANSWER_BACKEND`, `VR_SPEECH_BACKEND` = `provider`, `VR_OCR_BACKEND` = `vision`, `VR_EMBEDDING_BACKEND` = `local`, `VR_WEB_ORIGINS` = `["http://127.0.0.1:3100"]`, `VR_EMBEDDING_THREADS` = `4`. `VR_VERIFICATION_MODE` can stay unset (`standard`). Start the voice worker after the API with the same settings, LiveKit as in `CLAUDE.md`, and the website with `npm.cmd --prefix frontend run start -- --port 3100` and `VR_API_URL` = `http://127.0.0.1:8100` (built already). They were started from a Claude session and may stop with it. Only for Ollama also: `.tools\ollama-https\bridge.py` running, `SSL_CERT_FILE` = `.tools\ollama-https\bridge-cert.crt`, `VR_ALLOW_PRIVATE_ENDPOINTS` = `true`, `VR_ANSWER_SECONDS` = `300`, `VR_ANSWER_IDLE_SECONDS` = `180`
- The laptop has v1.2 since 2026-12-29: new packages, migration `0012`, website built for 8100. Its database is ahead of `main` until pull request 34 is merged
- The invented workbook and CSV file are made by `backend/tests/tabular_set.py`; no spreadsheet is committed
- Check on GitHub that a pull request is merged before building on it
- The local branch `notes-after-pr33` holds an older version of these notes, never pushed. Its F054 is about the time limit of the checks (F055 here)
- `var/` holds an operator, a workspace and three saved keys. Do not delete it. The last backup is from just before migration 0012 on 2026-12-29 (`VoiceRAG-backups` in the user's home folder), outside the project and without the secret files. The keys in a backup need `var/dev-secrets.json` to be readable
- `reindex` needs the API stopped and `VR_EMBEDDING_BACKEND=local`; without that setting it uses the simulated search model
- `rag-eval` runs on pull requests that touch its files, or started by hand on a branch; not on a push. The search model alone may run on the laptop with the user's approval and the API stopped (memory)
- `bench_grounding --workspace` is a paid run with the workspace's saved key: ask first
- `npm run build` writes to the folder the laptop's website runs from: rebuild only when restarting it
- Do not retune against the held-out part. The questions and false sentences of `passage_set.py` have been seen now, so a new decision needs new sentences
- The backend suite takes about 3 to 5 minutes in four parallel parts, each with its own `--basetemp`
- A Gemini key saved before 5A needs "Test" once, to list transcription models (D088)
- The real room test needs `VR_LIVEKIT_SERVER` set to the server's full path, and ports 7880 and 7882 free
- A red `benchmark` on speed alone is most likely the runner's CPU, AMD or not (D079, D122): rerun the job
- The 1,000-page test runs with a Qdrant server in GitHub Actions (D122)
