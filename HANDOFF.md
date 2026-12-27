# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-27
- **Phases 1 to 6 are finished and merged. Phase 7 (deployment) is on hold** until the user restarts it
- **Tables in PDF and Word files are merged** (pull request 20, F032). Read D118 to F038 in `MEMORY.md`
- **The search test for table rows and the fix for cut-off answers (B014) are merged** (pull request 21). The right row was found for all 135 questions, on one invented document (F037)
- **The laptop workspace is up to date (2026-12-27):** backed up, migration 0010, `reindex --read-files` done. 2 documents, 62 pages, 373 passages became 278 (F038). Website rebuilt; the app starts with real models. No question asked since
- **Open: pull request 23** (`search-many-documents`), not merged. Its `rag-eval` check fails because search misses its marks when 20 similar agreements share the workspace; see below
- **F030 is merged** (pull request 19): false sentences across languages, D109 to D117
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

## Search among many similar documents (pull request 23, Actions run 52075510122, 2026-12-27)
Questions where the passage with the right row reached the answer model. Marks: 0.90 within a language, 0.80 across.

| Question | English | Arabic | Across languages |
|---|---|---|---|
| About the first agreement, the others competing | 71 of 71 | 23 of 23 | 41 of 41 |
| A service only one agreement has, beside similar names | 42 of 50 | 39 of 50 | 0 of 100 |
| A service ten agreements have, naming the library | 6 of 40 | 18 of 40 | not asked |

Invented documents, built to look alike. No cause has been confirmed and nothing was changed. `MEMORY.md` gets its entry with that pull request.

## Not tested
- Search, answers and voice on the laptop workspace since the reindex of 2026-12-27
- `Qwen3.5-4B` on a GPU. On a CPU it misses the marks (D116), so strict workspaces have no better check yet
- No native Arabic reader has checked the labels, or the new Arabic texts on the settings screen
- A live question in one language about a document in the other, with the real search model and the judge
- Questions about tables with the real search and answer models together (each was measured alone: F036, F037); real Arabic documents with tables; tables in scanned pages
- A real Word file with paragraph cutting; voice with answers that give the rules first
- The client role in a browser (tests only); phone width of the chat, documents, assistant and operator pages
- From 5C: a noisy room, loudspeaker echo, push-to-talk with a real voice, OpenAI and OpenRouter speech, other browsers, real phones, restrictive networks

## Waiting on the user
- What to do about the search result of pull request 23
- Set the laptop workspace's daily question limit back to 200, any time after 03:00 Doha time on 2026-12-25 (it is 500 for testing)
- Remove the OpenAI key from the Default cloud environment, and the Gemini key when the measurements are done
- Phase 7: the server vendor, which costs money, and a lawyer for the terms and privacy wording

## Next Exact Task
On the laptop: ask a few questions with known answers about tables in the saved documents, in English and Arabic, and check the answers and the cited pages. This uses the saved provider keys and costs a little, so get the user's approval first.

## Know before starting
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project; use 3100 and 8100 and build the frontend with `VR_API_URL` set (B008). The worker then needs `VR_VOICE_API_URL=http://127.0.0.1:8100`
- To run the app with real models, start the API on 8100 with `VR_ANSWER_BACKEND`, `VR_SPEECH_BACKEND` = `provider`, `VR_OCR_BACKEND` = `vision`, `VR_EMBEDDING_BACKEND`, `VR_VERIFIER_BACKEND` = `local`, `VR_WEB_ORIGINS` = `["http://127.0.0.1:3100"]`, `VR_EMBEDDING_THREADS` = `4`. Only for Ollama also: `.tools\ollama-https\bridge.py` running, `SSL_CERT_FILE` = `.tools\ollama-https\bridge-cert.crt`, `VR_ALLOW_PRIVATE_ENDPOINTS` = `true`, `VR_ANSWER_SECONDS` = `300`, `VR_ANSWER_IDLE_SECONDS` = `180`
- Check on GitHub that a pull request is merged before building on it
- `var/` holds an operator, a workspace and three saved keys. Do not delete it. The last backup is from just before the update of 2026-12-27 (`VoiceRAG-backups` in the user's home folder), outside the project and without the secret files. The keys in a backup need `var/dev-secrets.json` to be readable
- `reindex` needs the API stopped and `VR_EMBEDDING_BACKEND=local`; without that setting it uses the simulated search model
- `rag-eval` runs on pull requests that touch its files, or started by hand on a branch; not on a push. The entailment model and the benchmark run only in GitHub Actions. The search model alone may run on the laptop with the user's approval and the API stopped (memory)
- Do not retune against the held-out part. The questions and false sentences of `passage_set.py` have been seen now, so a new decision needs new sentences
- The backend suite takes about 3 to 5 minutes in four parallel parts, each with its own `--basetemp`
- `python -m tests.table_set` rebuilds the invented agreement (needs LibreOffice)
- A Gemini key saved before 5A needs "Test" once, to list transcription models (D088)
- The real room test needs `VR_LIVEKIT_SERVER` set to the server's full path, and ports 7880 and 7882 free
- A red `benchmark` on an AMD runner is the CPU (D079): rerun the job
