# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-23
- **Phase:** 6 (lean admin) is finished and merged (pull request 12, 2026-12-23, all 9 GitHub checks passed)
- **Open branch:** `wrong-sentence-any-passage`, a test-only change that closes the gap of F025 (D104). Not pushed yet
- **Strict answers:** built, measured and switched off: no stricter step met every mark (D103)
- **Voice speed:** misses the target; the user accepted that for now (D098)
- **Frozen (D084):** `zeroshot-base` at 0.60 / 0.20 with the D077 evidence thresholds. Unchanged in Phase 6
- **Rule:** `AGENTS.md`, open source only. No package was added in Phase 6

## Built in Phase 6
- Migration `0008`: `presets`, page and member limits, the reviewed mark on reports, two indexes
- Backend: `api/preset.py`, `api/activity.py` (usage and audit log), `core/limits.py`; strict answers in `rag/pipeline.py`
- Screens: one menu for each workspace (`components/workspace-page.tsx`) with Ask, Documents, Settings, People, Assistant, Usage, Reports and Audit log; new limits on the operator's page
- `tests/test_admin.py`: every admin route for each role; a new route left out of the list fails the test
- `answer quality` in GitHub Actions now also prints the strict steps

## Test results
| Check | Result |
|---|---|
| Laptop, backend | ruff clean; 717 passed, 35 skipped (PostgreSQL, Linux, real models, and the room test, which was run on its own and passed) |
| Laptop, migration | SQLite: up to `0008`, down to `0007`, up again |
| Laptop, frontend | lint, typecheck, build and 9 detector tests pass |
| Laptop, browser | Every admin and operator page in English and Arabic (F023) |
| GitHub Actions | All 9 checks passed. Backend 1018 passed, 16 skipped, with PostgreSQL. `answer quality`: the normal values still meet every mark |

## Not tested
- Wrong sentences against every passage the model could cite, with the real models: the test is written (D104) and runs in GitHub Actions only
- The client role in a browser (tests only); phone width of the chat, documents, settings, assistant and operator pages
- From 5C: a noisy room, loudspeaker echo, push-to-talk with a real voice, OpenAI and OpenRouter speech, other browsers, real phones, restrictive networks

## Waiting on the user
- Approval to push `wrong-sentence-any-passage` and open its pull request; then the merge

## Next Exact Task
Read the table "Wrong sentences against any passage" from `answer quality`, record it in `MEMORY.md` and show it to the user before proposing any fix. Do not change thresholds or pass marks for it without approval. Then plan Phase 7.

## Know before starting
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project; use 3100 and 8100 and build the frontend with `VR_API_URL` set (B008). The worker then needs `VR_VOICE_API_URL=http://127.0.0.1:8100`
- `var/` holds an operator, a workspace and three saved keys. Do not delete it. It was backed up outside the project, without the secret files, and updated to `0008` on 2026-12-23
- A Gemini key saved before 5A needs "Test" once, to list transcription models (D088)
- The real room test needs `VR_LIVEKIT_SERVER` set to the server's full path, and ports 7880 and 7882 free
- Never run the benchmark, `rag-eval` or the real models on the laptop. Do not retune against the held-out part
- The backend suite takes about 7 minutes in three parallel parts, each with its own `--basetemp`
- A red `benchmark` on an AMD runner is the CPU (D079): rerun the job
- `test_an_authenticator_code_works_once` can fail on a code-window turn (B010)
