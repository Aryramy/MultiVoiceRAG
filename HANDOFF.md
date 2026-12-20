# Handoff

Rewrite this file at the end of each session. Keep it under one page.

## Current state
- **Last updated:** 2026-12-20
- **Phase:** 1 finished. Phase 2 not started
- **Git:** `main` is pushed to github.com/Aryramy/MultiVoiceRAG, a public repository

## Built
- Sign-in, two-step sign-in, password reset, invitations, three roles, workspace creation by the operator
- Workspace isolation in the app and in PostgreSQL
- English and Arabic interface for all of the above
- GitHub Actions checks on every push

## Test results
| Check | Result |
|---|---|
| Backend tests on SQLite and PGlite | 80 passed |
| App filters switched off | 17 isolation tests fail, as they should |
| Row-level security switched off on one table | 3 isolation tests fail, as they should |
| GitHub Actions on `main`, with a normal PostgreSQL 17 server | Passed |
| GitHub Actions on a branch with isolation broken | Failed, as it should |
| Frontend lint, types and production build | Passed |
| Operator and admin journey in the browser | Worked in both languages and at phone width |

## Not tested
- Real email delivery over SMTP
- The Arabic wording, which needs a fluent reader
- LiveKit access from the office network (Phase 5)

## Waiting on the user
- Approval to start Phase 2
- For Phase 2 testing: which provider keys they have (OpenAI, Gemini, OpenRouter). Keys are entered in the app, never in chat or files

## Next step
Start Phase 2 in `TASKS.md` with key encryption, rotation and the SSRF-safe client, then the provider adapters, then the key settings screen.

## Know before starting Phase 2
- `backend/app/core/crypto.py` does AES-256-GCM with a key version, but loads only one master key. Rotation must also cover `users.totp_secret`, which uses the same key.
- `provider_keys` is a tenant table: use `TenantMixin`, and add grants, a forced row-level security policy and cross-workspace tests in the same migration. `test_isolation.py` covers new tenant models in some tests automatically; its `two` fixture needs a row for each.
- Permission checks live in `backend/app/api/deps.py`. Use `AdminDep` for key routes, and `access.audit(...)` for every change.
- API errors are short codes. Each one needs an `error_...` text in both languages in `frontend/lib/i18n.ts`.
- Tests marked `postgres` are skipped on the laptop. They run in GitHub Actions, so a phase is not finished until that run passes.
- The laptop has no local database yet. Run "Update database" and "Create operator" from `CLAUDE.md` before using the app.
- No speech provider key exists yet. OpenRouter alone may not cover voice, so show which features each key unlocks.

---

## Template for the next handoff

```markdown
## Current state
- **Last updated:** YYYY-MM-DD
- **Phase:**
- **Branch and last commit:**

## Done this session
-

## Test results
| Check | Command | Result |
|---|---|---|

## Not finished or not tested
-

## Waiting on the user
-

## Next step
One specific action, with the files involved.
```
