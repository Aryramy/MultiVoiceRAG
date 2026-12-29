# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-29
- **Phases 1 to 6 are finished and merged. Phase 7 (deployment) is on hold** until the user restarts it
- **Tables in PDF and Word files are merged** (pull request 20, F032). Read D118 to F038 in `MEMORY.md`
- **The search test for table rows and the fix for cut-off answers (B014) are merged** (pull request 21). The right row was found for all 135 questions, on one invented document (F037)
- **The laptop workspace is up to date (2026-12-28):** migration 0011, reindexed for D120, website rebuilt. 3 documents, 65 pages, 292 passages. The app runs from `main` (`aa8a352`, restarted 2026-12-29) with real models
- **Search among similar documents is merged** (pull request 25, D120, F039); pull request 23 went in with it
- **Follow-up questions, part 1, are merged** (pull request 26, D121 to D124, F040). The right passage is found for 56 of 60, was 33; 2.0 s more, typical, accepted, with a limit of 5 s. **Part 2, the translated search, is merged** (pull request 27, D125, D126, F043)
- **F030 is merged** (pull request 19): false sentences across languages, D109 to D117. 93 of 255 still pass the local check (spoken answers)
- **New:** an admin may choose `gemini-3.8-flash` to check written answers (D115). Off until chosen. Needs migration 0010 (done on the laptop)
- **Unchanged:** the local check with its frozen values (D084) for spoken answers, strict workspaces and everyone who chooses nothing. The strict stop, six passages, prompt `answer-3`
- **Sign-in** is email and password only (D105). **Strict answers** stay off (D103). **Voice speed** misses the target; accepted for now (D098)
- **Rule:** `AGENTS.md`, open source only

## Results on tuning sentences
| | Today's local check | `gemini-3.8-flash`, whole answers, app code |
|---|---|---|
| False let through | 93 of 255 | 0 of 255 |
| True blocked | 38 of 234 | 1 of 234 |
| Attacks let through | 12 of 48 | 0 of 48 |
| Delay, 95% | 0.86 s a sentence (model alone) | 5.8 s an answer; the user accepted 5 s |

**Final run on unseen sentences (D117), once:** 2 of 360 false let through, 0 of 260 true blocked, p95 4.3 s. All marks met.

## Search among many similar documents (real search model, runs 52075510122 and 52087199734, 2026-12-27)
Questions where the passage with the right row reached the answer model. Marks: 0.90 within a language, 0.80 across.

| Question | Before | Now |
|---|---|---|
| About the first agreement, the others competing | 135 of 135 | 135 of 135 |
| A service only one agreement has, same language | 81 of 100 | 100 of 100 |
| The same, across languages | 0 of 100 | 73 of 100, below the mark, accepted |
| A service many agreements have, naming the library | 24 of 80 | 80 of 80 |

Accepted too: two more wrong sentences could pass the local check (4 of 49, was 3; 63 of 120, was 62). The held-out part is unchanged: nothing wrong sent, no hidden document given.

## Not tested
- The fix proposed in F044 with the real models
- Whole answers and live voice with follow-up questions or the translated search and a real model; answers from the laptop's documents since the new search
- `Qwen3.5-4B` on a GPU. On a CPU it misses the marks (D116), so strict workspaces have no better check yet
- No native Arabic reader has checked the labels, or the new Arabic texts on the settings screen
- A question across languages with the real search model and the judge together
- Questions about tables with the real search and answer models together (each was measured alone: F036, F037); real Arabic documents with tables; tables in scanned pages
- A real Word file with paragraph cutting; voice with answers that give the rules first
- The client role in a browser (tests only); phone width of the chat, documents, assistant and operator pages
- From 5C: a noisy room, loudspeaker echo, push-to-talk with a real voice, OpenAI and OpenRouter speech, other browsers, real phones, restrictive networks

## Waiting on the user
- Yes or no to the fix of F044
- A first try of a follow-up question, and of a question about a document in the other language, on the laptop, in chat and voice
- Set the laptop workspace's daily question limit back to 200, any time after 03:00 Doha time on 2026-12-25 (it is 500 for testing)
- Remove the OpenAI key from the Default cloud environment, and the Gemini key when the measurements are done
- Phase 7: the server vendor, which costs money, and a lawyer for the terms and privacy wording

## Next Exact Task
**Paused by the user on 2026-12-29.** Work is on branch `name-the-document` (pushed, no pull request, app code unchanged). `main` is `aa8a352`, no pull request is open.
1. The local check blocks true sentences that open with their document's name (F044). A fix is proposed and **the user has not said yes yet: ask first.** Then move `without_opening` from `backend/tests/test_title_opening.py` into the local check in `backend/app/rag/check.py`, for chat and voice, only when all citations belong to that one document. No threshold, strict stop or number rule changes. Measure with the real models in GitHub Actions (`rag-eval`, `only=titles`, free): all 256 true sentences expected, no wrong fact sent that is stopped without the name. `bench_titles.py` needs this way added; its `crowd` part takes 22 minutes, so split it
2. Then a pull request, the merge and a restart of the laptop's app, each after asking
3. A final live test on the laptop with the user's documents: English and Arabic, chat and voice, tables, follow-ups, across languages (paid, ask first)
4. Then the user decides on Phase 7: a small pilot or a full launch, and signs off the known rate of F030 for spoken answers

## Know before starting
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project; use 3100 and 8100 and build the frontend with `VR_API_URL` set (B008). The worker then needs `VR_VOICE_API_URL=http://127.0.0.1:8100`
- To run the app with real models, start the API on 8100 with `VR_ANSWER_BACKEND`, `VR_SPEECH_BACKEND` = `provider`, `VR_OCR_BACKEND` = `vision`, `VR_EMBEDDING_BACKEND`, `VR_VERIFIER_BACKEND` = `local`, `VR_WEB_ORIGINS` = `["http://127.0.0.1:3100"]`, `VR_EMBEDDING_THREADS` = `4`. Start the voice worker after the API with the same settings, LiveKit as in `CLAUDE.md`, and the website with `npm.cmd --prefix frontend run start -- --port 3100` and `VR_API_URL` = `http://127.0.0.1:8100` (built already). They were started from a Claude session and may stop with it. Only for Ollama also: `.tools\ollama-https\bridge.py` running, `SSL_CERT_FILE` = `.tools\ollama-https\bridge-cert.crt`, `VR_ALLOW_PRIVATE_ENDPOINTS` = `true`, `VR_ANSWER_SECONDS` = `300`, `VR_ANSWER_IDLE_SECONDS` = `180`
- Check on GitHub that a pull request is merged before building on it
- `var/` holds an operator, a workspace and three saved keys. Do not delete it. The last backup is from just before migration 0011 on 2026-12-28 (`VoiceRAG-backups` in the user's home folder), outside the project and without the secret files. The keys in a backup need `var/dev-secrets.json` to be readable
- `reindex` needs the API stopped and `VR_EMBEDDING_BACKEND=local`; without that setting it uses the simulated search model
- `rag-eval` runs on pull requests that touch its files, or started by hand on a branch; not on a push. The entailment model and the benchmark run only in GitHub Actions. The search model alone may run on the laptop with the user's approval and the API stopped (memory)
- Do not retune against the held-out part. The questions and false sentences of `passage_set.py` have been seen now, so a new decision needs new sentences
- The backend suite takes about 3 to 5 minutes in four parallel parts, each with its own `--basetemp`
- A Gemini key saved before 5A needs "Test" once, to list transcription models (D088)
- The real room test needs `VR_LIVEKIT_SERVER` set to the server's full path, and ports 7880 and 7882 free
- A red `benchmark` on speed alone is most likely the runner's CPU, AMD or not (D079, D122): rerun the job
- The 1,000-page test runs with a Qdrant server in GitHub Actions (D122)
