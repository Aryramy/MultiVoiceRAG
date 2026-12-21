# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-21
- **Phase:** 4 (text RAG) built on branch `phase-4-text-rag`, pull request open, not merged. The user merges. Phase 3D (pull request #4) is merged
- **Rule:** `AGENTS.md`, open source only. No new packages in Phase 4

## Built in 4
- Search: per-workspace collections with dense and sparse IDF vectors and RRF (D066); `python -m app.cli reindex` for version-1 collections
- Pipeline `rag/pipeline.py`, shared by text now and voice in Phase 5: length, language, greeting, quota, settings, strict-local and Gemini paid-plan gate, search, evidence check, injection filter (D070), streamed generation, sentence check per sentence (D068), stop on the first failure
- Answer models: OpenAI, OpenRouter, OpenAI-compatible and Gemini streaming through the SSRF-safe client (`SafeClient.stream_post`), simpler-settings retry, cleaned error codes. `VR_ANSWER_BACKEND=simulated` locally
- Tables `chat_settings`, `conversations`, `messages`, `citations`, `answer_reports`, `usage_events` (migration 0005) with grants and forced RLS
- API `/api/workspaces/{id}/chat/...`: settings, quotas, conversations, streamed messages (SSE), citations, reports
- Screens: `/{locale}/workspaces/{id}/chat` for every role (direction per message, `<bdi>` titles, citation markers, passage view, download, report); answer-model settings on the workspace page for admins. All strings in English and Arabic
- Retention sweep in the worker; deleted sources show "source removed" (D073)
- Bilingual test set `tests/rag_set.py` (90 invented items) and `test_rag_eval.py` + `rag-eval.yml` (grid search on 60%, pass marks on 40%, D071)

## Test results (all seen, not assumed)
| Check | Result |
|---|---|
| Laptop (Windows, SQLite), before the pull request | 567 passed, 30 skipped (PostgreSQL-only, scale, benchmark and BGE-M3 eval tests) |
| ruff check, ruff format | Clean |
| Frontend lint, typecheck, build (`VR_API_URL` = 8100) | Clean |
| Browser, ports 8100 and 3100, throwaway data | English and Arabic questions answered with citations, passage opens, refusal for an unanswerable question, Arabic screen right to left with each message in its own direction, report sent; no console errors; API log has no question or answer text |
| `checks` in Actions, PostgreSQL 17 | ACTIONS_CHECKS |
| `answer quality` in Actions, BGE-M3 | ACTIONS_EVAL |

## Not tested
- Any real language model: answers came from the simulated model (browser) or a scripted writer (eval). A live run needs the user's key and approval at the time
- The sentence check's limits (D069): no entailment; across languages only meaning is checked; names are not compared across scripts
- Phone-sized window, a long conversation list, voice path (Phase 5), the chat screen with PostgreSQL behind it
- The reindex command on a real version-1 collection with BGE-M3 (tested with fake embedders)

## Waiting on the user
- Review and merge the pull request

## Next step
Phase 5 (voice) in `TASKS.md`, after the merge

## Know before starting
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project; use 3100 and 8100, and build the frontend with `VR_API_URL` set (B008, F010, F011)
- `var/` holds an operator, a workspace and three saved keys. Do not delete it. Any search data in it predates version 2: run `python -m app.cli reindex` before asking questions there
- Never run the benchmark or `rag-eval` on the laptop (about 3 GB)
- `test_an_authenticator_code_works_once` can fail on a code-window turn (B010)
