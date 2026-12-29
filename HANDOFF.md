# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-29
- **The user set a finish plan of four milestones** (`TASKS.md`, "Finish plan"): a stop for approval after each. Phase 7 (deployment) stays on hold
- **Milestone 1 is merged** (pull request 28, `main` is `5febc29`): one language model checks every answer, written and spoken (D127, D128)
- **Milestone 2 (Docling) is dropped** (F047, D129): today's PDF and Word reader stays
- **Milestone 3 is run and approved, on branch `milestone-3` with a pull request open.** It adds only tests and notes
- **The laptop's app runs the merged code,** with `gemini-3.8-flash` chosen to answer and to check
- **Strict workspaces (`strict_local_only`) are refused:** no local model has met the marks (F046)
- **Rule:** `AGENTS.md`, open source only

## Milestone 3 (F048, F049)
| | Result | |
|---|---|---|
| Tests, lint, website and voice on `main`, GitHub Actions | 1,296 passed, 30 skipped | met |
| `rag-eval` on `main` | 36 of 36 held-out questions found | met |
| 36 new sentences, as whole answers | 0 of 18 false let through, 0 of 18 true blocked | met |
| The same, one sentence a call | 0 of 18, 1 of 18 | met |
| Strict workspace | no outside call, refusals in both languages | met |
| Live chat, English and Arabic | 6 of 6 right | met |
| Live voice, Arabic | 6 of 6 heard and right | met |
| Live voice, English | 3 of 6 right, 3 misheard and refused | **weak** |
| Time to the first spoken answer | typical 9.8 s, 17.4 s at 95% | recorded, not tuned |

## Not tested
- A real person's voice in English: is the mishearing of F049 the synthetic voice, the way to the room, or the model? Gaps in the sound were in the recording, perhaps only there
- Tables in a PDF in the live app (the live check used a text file)
- No native Arabic reader has checked the labels or the new Arabic refusals
- Real Arabic documents with tables; tables in scanned pages; a real Word file with paragraph cutting
- The client role in a browser; phone width of the chat, documents, assistant and operator pages
- From 5C: a noisy room, loudspeaker echo, push-to-talk with a real voice, OpenAI and OpenRouter speech, other browsers, real phones, restrictive networks

## Waiting on the user
- The merge of Milestone 3, and 4 to 5 English questions in their own voice in the running app. The synthetic mishearing and the delay are not to be worked on
- In Milestone 4, a yes to deleting what Milestone 1 left unused: `adapters/verifiers.py`, `adapters/verifier_models.py`, the `fetch-verifier-model` command, the `VR_VERIFIER_*` settings, `test_verifiers.py`, `test_verifier_wiring.py`, `test_verifier_cost.py`, `bench_local.py`, `answer_diagnostics.py`, the `verifier-benchmark` job; and the local branch `docling-license-check`
- The user removes `lantern-agreement-test.txt` and the second food menu from the laptop's workspace
- Remove the OpenAI key from the Default cloud environment, and the Gemini key when the measurements are done
- Phase 7: the server vendor, which costs money, and a lawyer for the terms and privacy wording

## Next Exact Task
1. Check on GitHub that Milestone 3 is merged, and ask for the result of the voice test. Do not tune the judge, and do not run `only=instruct` or the regression set again
2. Milestone 4: the clean-up above, the question limit back to 200 a day (the laptop's workspace has 500), a check that the repository holds no real documents, names or secrets, the last notes (also `ARCHITECTURE.md`) with the v1 numbers, all checks green, and a stop before the push. Ask before deleting a branch on GitHub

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
