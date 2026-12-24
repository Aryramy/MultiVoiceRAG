# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-24
- **Phase 7 is on hold** at the user's request while they test the app on the laptop
- **Waiting for review:** answer refusals, pull request from `reworded-answers` to `main`; it also carries the `project-settings` commit. Two causes: the sentence check blocked true sentences (improved), and the deciding rule sometimes ranks just below the six passages the model gets (F029, not changed). Prompt `answer-3` is kept and measured (D106). The strict stop stays. Rejected after measuring: figures from the question in the number check (no gain) and joined passages (new leaks)
- **Phase:** 6 (lean admin) is finished and merged (pull request 12, 2026-12-23, all 9 GitHub checks passed)
- **Merged after Phase 6 (2026-12-23):** pull requests 13, wrong sentences against every citation (D104, F028); 14, password-only sign-in (D105); and 15, notes. All GitHub checks passed on each
- **Last branch:** `project-settings`: `CLAUDE.md`, `.claude/settings.json` and this file only. Check whether it is merged before starting a new branch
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

## Changed after Phase 6: password-only sign-in (D105)
- Two-step routes, checks, screens, texts, `pyotp` and `qrcode.react` are gone; migration `0009` drops the stored data
- `tests/test_migrations.py` runs `0009` up, down and up with an account and a session in place

## Test results
| Check | Result |
|---|---|
| Laptop, backend, password-only sign-in | ruff clean; 722 passed, 1 failed, 35 skipped. The failed rotation test relied on the two-step secret; it was fixed and its file passed |
| Laptop, migration | SQLite: `0009` up, down and up |
| Laptop, frontend | lint, typecheck, build and 9 detector tests pass |
| Laptop, browser | Password-only sign-in: admin in English, operator in Arabic. The Phase 6 pages: F023 |
| GitHub Actions, pull request 14 | All 8 checks passed. Backend 1025 passed, 16 skipped, with PostgreSQL and migration `0009` |

## Not tested
- The client role in a browser (tests only); phone width of the chat, documents, settings, assistant and operator pages
- From 5C: a noisy room, loudspeaker echo, push-to-talk with a real voice, OpenAI and OpenRouter speech, other browsers, real phones, restrictive networks

- Arabic questions about Arabic documents with a real answer model. So far Arabic questions were asked about an English document, where the word check does not run and the entailment limit is 0.20
- Voice with answers that give the rules first and the deciding rule last: length, time to the point, and Arabic speech

- `rag-eval` in GitHub Actions on this branch, and full-size OpenAI models on Q7 and Q44

## Waiting on the user
- Set the laptop workspace's daily question limit back to 200, any time after 03:00 Doha time on 2026-12-25 (it is 500 for testing)
- The merge of `project-settings`, if it is still open
- Phase 7: the server vendor, which costs money, and a lawyer for the terms and privacy wording

## Next Exact Task
The user reviews and merges the `reworded-answers` pull request; `answer-3` was the last prompt pass. Then decide on F029. F028 is a known weakness: no threshold or pass-mark change for it without approval.

## Know before starting
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project; use 3100 and 8100 and build the frontend with `VR_API_URL` set (B008). The worker then needs `VR_VOICE_API_URL=http://127.0.0.1:8100`
- `var/` holds an operator, a workspace and three saved keys. Do not delete it. It was backed up outside the project, without the secret files, and updated to `0009` on 2026-12-23; the user signed in to it afterwards. The keys in a backup need `var/dev-secrets.json` to be readable
- A Gemini key saved before 5A needs "Test" once, to list transcription models (D088)
- The real room test needs `VR_LIVEKIT_SERVER` set to the server's full path, and ports 7880 and 7882 free
- Never run the benchmark, `rag-eval` or the real models on the laptop. Do not retune against the held-out part
- The backend suite takes about 7 minutes in three parallel parts, each with its own `--basetemp`
- A red `benchmark` on an AMD runner is the CPU (D079): rerun the job
