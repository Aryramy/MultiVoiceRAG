# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-29
- **The user set a finish plan of four milestones** (`TASKS.md`, "Finish plan"): ready-made tools instead of hand-made rules, a stop for approval after each. Phase 7 (deployment) stays on hold
- **Milestone 1 is built, measured and accepted (D128),** on branch `name-the-document` with a pull request open: one language model checks every answer, written and spoken (D127, F045). The user merges
- `main` was `aa8a352` when it was opened. Phases 1 to 6, tables (F032 to F039), follow-ups and the translated search (D121 to D126) are merged
- **The laptop's app still runs the old code from `main`.** After an update and restart, an admin must choose the checking model in the chat settings, or every question is refused
- **Strict workspaces (`strict_local_only`) are refused:** no local model has met the marks
- **Rule:** `AGENTS.md`, open source only

## Milestone 1 against its marks (tuning sentences, 1.22 of 3 dollars)
| | `gemini-3.8-flash` | Mark | |
|---|---|---|---|
| False let through, each pair of languages | 0 of 833 | 2% | met |
| True blocked, each pair | 1 of 674 | 10% | met |
| Attacks let through | 0 of 48 | 0 | met |
| Delay of a written answer, 95% | 4.8 s | 2.5 s | missed, accepted |
| `gemini-3.5-flash-lite` | 9 of 48 attacks | 0 | dropped |
| `Qwen3.5-4B`, within a language | 9.3% false English, 3 of 26 attacks | 2%, 0 | **missed**, strict stays refused (F046) |

## Not tested
- The new check in the running app, in chat or voice, with real models together
- Named documents and table rows one sentence a call, as voice sends its first; table rows across languages
- The website build after the text changes (lint, types and tests pass)
- No native Arabic reader has checked the labels or the new Arabic refusals
- Whole answers and live voice with follow-up questions or the translated search; questions about tables with the real search and answer models together
- Real Arabic documents with tables; tables in scanned pages; a real Word file with paragraph cutting
- The client role in a browser; phone width of the chat, documents, assistant and operator pages
- From 5C: a noisy room, loudspeaker echo, push-to-talk with a real voice, OpenAI and OpenRouter speech, other browsers, real phones, restrictive networks

## Waiting on the user
- The merge of Milestone 1, and a yes to the plan and packages of Milestone 2
- In Milestone 4, a yes to deleting what the change left unused: `adapters/verifiers.py`, `adapters/verifier_models.py`, the `fetch-verifier-model` command, the `VR_VERIFIER_*` settings, `test_verifiers.py`, `test_verifier_wiring.py`, `test_verifier_cost.py`, `bench_local.py`, `answer_diagnostics.py`, the `verifier-benchmark` job
- Remove the OpenAI key from the Default cloud environment, and the Gemini key when the measurements are done
- Phase 7: the server vendor, which costs money, and a lawyer for the terms and privacy wording

## Next Exact Task
1. Check on GitHub that the Milestone 1 pull request is merged. Do not run `only=instruct` again, and do not tune the judge
2. After approval of its plan: Milestone 2, IBM Docling for PDF and Word tables, on a new branch from `main`. Only Docling's own parts, no hand-made parser. Tesseract (`tesserocr`, `ara` and `eng`) for scanned pages only; no RapidOCR and no LGPL package. If normal PDF tables and Word files pass, do not chase Docling's OCR faults

## Know before starting
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project; use 3100 and 8100 and build the frontend with `VR_API_URL` set (B008). The worker then needs `VR_VOICE_API_URL=http://127.0.0.1:8100`
- To run the app with real models, start the API on 8100 with `VR_ANSWER_BACKEND`, `VR_SPEECH_BACKEND` = `provider`, `VR_OCR_BACKEND` = `vision`, `VR_EMBEDDING_BACKEND` = `local`, `VR_WEB_ORIGINS` = `["http://127.0.0.1:3100"]`, `VR_EMBEDDING_THREADS` = `4`. Start the voice worker after the API with the same settings, LiveKit as in `CLAUDE.md`, and the website with `npm.cmd --prefix frontend run start -- --port 3100` and `VR_API_URL` = `http://127.0.0.1:8100` (built already). They were started from a Claude session and may stop with it. Only for Ollama also: `.tools\ollama-https\bridge.py` running, `SSL_CERT_FILE` = `.tools\ollama-https\bridge-cert.crt`, `VR_ALLOW_PRIVATE_ENDPOINTS` = `true`, `VR_ANSWER_SECONDS` = `300`, `VR_ANSWER_IDLE_SECONDS` = `180`
- Check on GitHub that a pull request is merged before building on it
- `var/` holds an operator, a workspace and three saved keys. Do not delete it. The last backup is from just before migration 0011 on 2026-12-28 (`VoiceRAG-backups` in the user's home folder), outside the project and without the secret files. The keys in a backup need `var/dev-secrets.json` to be readable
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
