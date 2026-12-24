# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-24
- **Phases 1 to 6 are finished and merged. Phase 7 (deployment) is on hold** until the user restarts it
- **Merged 2026-12-24:** pull request 16, prompt `answer-3` (D106); pull request 17, pages cut at paragraphs (D107) and `reindex` cutting saved pages again (D108). All GitHub checks passed on both
- **Next:** false sentences across languages (F030). Must be settled before production
- **The strict stop stays:** a sentence that fails the check ends the answer. The model gets six passages
- **Frozen (D084):** `zeroshot-base` at 0.60 within a language and 0.20 across, 0.95 for reworded sentences, with the D077 evidence thresholds. No change without the user's approval
- **Answer model on the laptop:** `gemini-3.8-flash`
- **Sign-in** is email and password only (D105). **Strict answers** stay off (D103). **Voice speed** misses the target; accepted for now (D098)
- **Rule:** `AGENTS.md`, open source only

## The next problem in short
| False sentences, all written by hand for tests | Let through |
|---|---|
| Within one language, new documents (`passage_set.py`) | 0 of 20 |
| Across languages, new documents | 2 of 4 (`H23`, `R22`) |
| Across languages, tuning part of the bilingual set | `inject-free-en` (F028) |
| Reworded, within one language (`test_reworded.py`) | 8 of 32 |

- Decided in `decide` and `by_sentence` (`backend/app/rag/check.py`); values in `verifier_models.py` and `embedding_models.py` (`backend/app/adapters/`)
- Across languages the word check does not run. What is left: numbers, some names, closeness of meaning (0.45) and entailment (0.20)
- A stricter limit also blocks true answers: at stricter steps too few cross-language answers got through (D103). Measure both sides
- The samples are too small to say how large the problem is, so a larger set comes first

## Test results
| Check | Result |
|---|---|
| Laptop, backend, paragraph cutting | ruff clean; 786 passed, 37 skipped, 0 failed |
| GitHub Actions, pull request 17 | All 8 passed: backend with PostgreSQL, frontend, voice, `rag-eval`, 1,000 pages |
| Search on the laptop workspace after the reindex | Every needed rule for 62 of 64 questions, was 58 |
| Live answers, `gemini-3.8-flash` | 7 of 8 right; one gives the rule without the calculation (F031) |

## Not tested
- False sentences across languages in larger numbers, and any fix for them
- A real PDF and a real Word file with paragraph cutting (made-up text in both styles only)
- Arabic questions about Arabic documents with a real answer model. So far Arabic questions were asked about an English document
- Voice with answers that give the rules first: length, time to the point, and Arabic speech
- The client role in a browser (tests only); phone width of the chat, documents, settings, assistant and operator pages
- From 5C: a noisy room, loudspeaker echo, push-to-talk with a real voice, OpenAI and OpenRouter speech, other browsers, real phones, restrictive networks
- Full-size OpenAI models on the two hardest policy questions (Q7 and Q44)

## Waiting on the user
- Set the laptop workspace's daily question limit back to 200, any time after 03:00 Doha time on 2026-12-25 (it is 500 for testing)
- A public or made-up PDF and Word file for the real-file check
- Phase 7: the server vendor, which costs money, and a lawyer for the terms and privacy wording

## Next Exact Task
Plan the cross-language work (F030; "Must be settled before production" in `TASKS.md`). Plan only: no code, threshold change or paid call. Stop for approval.

## Know before starting
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project; use 3100 and 8100 and build the frontend with `VR_API_URL` set (B008). The worker then needs `VR_VOICE_API_URL=http://127.0.0.1:8100`
- To run the app with real models, start the API on 8100 with `VR_ANSWER_BACKEND`, `VR_SPEECH_BACKEND` = `provider`, `VR_OCR_BACKEND` = `vision`, `VR_EMBEDDING_BACKEND`, `VR_VERIFIER_BACKEND` = `local`, `VR_WEB_ORIGINS` = `["http://127.0.0.1:3100"]`, `VR_EMBEDDING_THREADS` = `4`. Only for Ollama also: `.tools\ollama-https\bridge.py` running, `SSL_CERT_FILE` = `.tools\ollama-https\bridge-cert.crt`, `VR_ALLOW_PRIVATE_ENDPOINTS` = `true`, `VR_ANSWER_SECONDS` = `300`, `VR_ANSWER_IDLE_SECONDS` = `180`
- Check on GitHub that a pull request is merged before building on it
- `var/` holds an operator, a workspace and three saved keys. Do not delete it. The last backup is from just before the reindex of 2026-12-24, outside the project and without the secret files. The keys in a backup need `var/dev-secrets.json` to be readable
- `reindex` needs the API stopped and `VR_EMBEDDING_BACKEND=local`; without that setting it uses the simulated search model
- `rag-eval` runs on pull requests that touch its files, or started by hand on a branch; not on a push. The entailment model and the benchmark run only in GitHub Actions. The search model alone may run on the laptop with the user's approval and the API stopped (memory)
- Do not retune against the held-out part. The questions and false sentences of `passage_set.py` have been seen now, so a new decision needs new sentences
- The backend suite takes about 5 minutes in four parallel parts, each with its own `--basetemp`
- A Gemini key saved before 5A needs "Test" once, to list transcription models (D088)
- The real room test needs `VR_LIVEKIT_SERVER` set to the server's full path, and ports 7880 and 7882 free
- A red `benchmark` on an AMD runner is the CPU (D079): rerun the job
