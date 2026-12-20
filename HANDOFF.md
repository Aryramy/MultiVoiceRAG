# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-20
- **Phase:** 3A finished and merged (pull request #1). 3B not started
- **Git:** 3A is on `main` at github.com/Aryramy/MultiVoiceRAG, a public repository

## Built in 3A
- Migration `0003_documents`: all document, job, OCR, embedding-space and deletion tables
- `ingestion/leases.py`: claim, renew and `fenced` saves
- `adapters/files.py`: quarantine, then storage under generated names
- `ingestion/inspect_file.py`, run by `ingestion/sandbox.py` in a separate limited process
- `api/documents.py`: reserve, upload, list and read. Admins only. No screen yet

## Test results
| Check | Result |
|---|---|
| Backend tests on the laptop (SQLite) | 231 passed, 20 skipped (19 PostgreSQL, 1 Linux only) |
| Backend lint and format, frontend lint and typecheck | Passed |
| Real local server: 200 MB accepted, one byte more refused | Passed; API memory rose by 10 MB |
| Dropped connection on a real server | Upload closed, nothing left on disk |
| Migration on a database with data, down and up again (SQLite) | Passed |
| GitHub Actions on the pull request, with PostgreSQL 17 and the frontend build | Passed |

## Not tested
- Upload from a browser: there is no screen until 3D
- Migration `0003` on the laptop's own database. Run the "Update database" command in `CLAUDE.md`
- Real-world PDF and Word files: every sample is generated
- Downgrade on PostgreSQL
- Arabic wording of the new error messages, by a fluent speaker
- Virus scanning does not exist. It is not in the approved design
- From Phase 2: an OpenAI-compatible server, rotation on a real deployment, real email, LiveKit

## Waiting on the user
- Approval to start 3B, in a new session from the updated `main`

## Next step
3B in `TASKS.md`: parsing, Arabic quality, vector module, worker and kill tests. Show a short plan and wait for approval, then work on a branch and open a pull request.

## Know before starting 3B
- Accepted uploads stay `queued`, with a waiting `ingestion_jobs` row. `claim` picks up jobs for one workspace at a time.
- `fenced` needs a session without an open transaction. Pass `state=` to finish, pause or requeue a job.
- `claim` has no limit on attempts. The worker must stop a file that keeps crashing it.
- Put the lease's `attempt` in each vector's ID and payload. See Ingestion in `ARCHITECTURE.md`.
- Publishing needs an `embedding_spaces` row; the database refuses a searchable version without one.
- The sandbox gives its child almost no environment. Parse files there too.
- DOCX: join text runs without a space, and separate tabs, breaks, paragraphs and cells.
- `strict_local_only` is stored but not enforced until 3C.
- `qdrant-client` is installed but unused so far.
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`, signed in. A session opened before the app restarts may not find plain `gh`.
- The laptop clock was about 5 minutes slow. Ports 3000 and 8000 belong to another project.
- The local database holds an operator and a workspace with three saved keys. Do not delete `var/`.
