# Handoff

Rewrite this file at the end of each session. Keep it under one page.

## Current state
- **Last updated:** 2026-12-20
- **Phase:** 1. Built and tested on the laptop. Not finished: GitHub steps remain
- **Git:** initialised on `main`, nothing committed or pushed

## Built
- Sign-in, two-step sign-in, password reset, invitations, three roles, workspace creation by the operator
- Workspace isolation in the app and in PostgreSQL
- English and Arabic interface for all of the above
- GitHub Actions file, not run yet

## Test results
| Check | Result |
|---|---|
| Backend tests on SQLite and PGlite | 80 passed |
| App filters switched off | 17 isolation tests fail, as they should |
| Row-level security switched off on one table | 3 isolation tests fail, as they should |
| Frontend lint, types and production build | Passed |
| Operator and admin journey in the browser | Worked in both languages and at phone width |

## Not tested
- A normal PostgreSQL server with separate owner and app accounts; GitHub Actions will do this
- Real email delivery over SMTP
- The Arabic wording, which needs a fluent reader
- LiveKit access from the office network (Phase 5)

## Waiting on the user
- An empty private GitHub repository and its address (the `gh` command is not installed)
- Approval to commit and push. The employer's permission is confirmed

## Next step
Commit, create the private repository, push, and get the first GitHub Actions run green. Then break an isolation test on a branch to confirm the checks go red. Phase 1 is finished after that.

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
