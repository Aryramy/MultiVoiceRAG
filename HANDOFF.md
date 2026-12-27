# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-27
- **Phases 1 to 6 are finished and merged. Phase 7 (deployment) is on hold** until the user restarts it
- **Tables in PDF and Word files are merged** (pull request 20, F032). Read D118 to F037 in `MEMORY.md`
- **The search test for table rows and the fix for cut-off answers (B014) are merged** (pull request 21). The right row was found for all 135 questions, on one invented document (F037)
- **F030 is merged** (pull request 19): false sentences across languages, D109 to D117
- **New:** an admin may choose `gemini-3.8-flash` to check written answers (D115). Off until chosen. Needs migration 0010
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

## Not tested
- `Qwen3.5-4B` on a GPU. On a CPU it misses the marks (D116), so strict workspaces have no better check yet
- No native Arabic reader has checked the labels, or the new Arabic texts on the settings screen
- A live question in one language about a document in the other, with the real search model and the judge
- Questions about tables with the real search and answer models together (each was measured alone: F036, F037); finding a row among many documents; real Arabic documents with tables; tables in scanned pages
- A real Word file with paragraph cutting; voice with answers that give the rules first
- The client role in a browser (tests only); phone width of the chat, documents, assistant and operator pages
- From 5C: a noisy room, loudspeaker echo, push-to-talk with a real voice, OpenAI and OpenRouter speech, other browsers, real phones, restrictive networks

## Waiting on the user
- Set the laptop workspace's daily question limit back to 200, any time after 03:00 Doha time on 2026-12-25 (it is 500 for testing)
- Remove the OpenAI key from the Default cloud environment, and the Gemini key when the measurements are done
- Phase 7: the server vendor, which costs money, and a lawyer for the terms and privacy wording

## Next Exact Task
On the laptop: back up, then `reindex --read-files`, so that saved documents get the new table rows.

## Know before starting
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project; use 3100 and 8100 and build the frontend with `VR_API_URL` set (B008). The worker then needs `VR_VOICE_API_URL=http://127.0.0.1:8100`
- To run the app with real models, start the API on 8100 with `VR_ANSWER_BACKEND`, `VR_SPEECH_BACKEND` = `provider`, `VR_OCR_BACKEND` = `vision`, `VR_EMBEDDING_BACKEND`, `VR_VERIFIER_BACKEND` = `local`, `VR_WEB_ORIGINS` = `["http://127.0.0.1:3100"]`, `VR_EMBEDDING_THREADS` = `4`. Only for Ollama also: `.tools\ollama-https\bridge.py` running, `SSL_CERT_FILE` = `.tools\ollama-https\bridge-cert.crt`, `VR_ALLOW_PRIVATE_ENDPOINTS` = `true`, `VR_ANSWER_SECONDS` = `300`, `VR_ANSWER_IDLE_SECONDS` = `180`
- Check on GitHub that a pull request is merged before building on it
- `var/` holds an operator, a workspace and three saved keys. Do not delete it. The last backup is from just before the reindex of 2026-12-24, outside the project and without the secret files. The keys in a backup need `var/dev-secrets.json` to be readable
- `reindex` needs the API stopped and `VR_EMBEDDING_BACKEND=local`; without that setting it uses the simulated search model
- `rag-eval` runs on pull requests that touch its files, or started by hand on a branch; not on a push. The entailment model and the benchmark run only in GitHub Actions. The search model alone may run on the laptop with the user's approval and the API stopped (memory)
- Do not retune against the held-out part. The questions and false sentences of `passage_set.py` have been seen now, so a new decision needs new sentences
- The backend suite takes about 3 to 5 minutes in four parallel parts, each with its own `--basetemp`
- `python -m tests.table_set` rebuilds the invented agreement (needs LibreOffice)
- A Gemini key saved before 5A needs "Test" once, to list transcription models (D088)
- The real room test needs `VR_LIVEKIT_SERVER` set to the server's full path, and ports 7880 and 7882 free
- A red `benchmark` on an AMD runner is the CPU (D079): rerun the job
