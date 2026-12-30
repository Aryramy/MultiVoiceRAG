# Universal VoiceRAG

Multi-tenant, bilingual (English and Arabic) voice and text RAG SaaS. Developed on a locked-down Windows laptop, deployed to our own servers in Europe.

**Status:** see `HANDOFF.md`.

**Open source only:** `AGENTS.md` holds the open-source rule and core guardrails, and it wins over anything here.

## Start of every session

1. Read `HANDOFF.md`, then the current phase in `TASKS.md`.
2. Read only the parts of `ARCHITECTURE.md` the task needs.
3. Search `MEMORY.md` before revisiting a decision or debugging a familiar problem.

## Hard rules

### Local environment
- The laptop has **no admin rights and no Docker**. Never require or suggest Docker, WSL, Windows services, firewall or registry changes, or any installer that needs elevation.
- Everything local runs from the project folder: Python 3.12 in `.venv`, project-local `node_modules`, SQLite, embedded Qdrant, in-process worker.
- `Dockerfile`s and `docker-compose.prod.yml` are for the cloud only. No local command or test may depend on them.
- RAM is tight (16 GB, about 2 GB free when checked). One worker, small files, fake embeddings by default.

### Autonomous local maintenance
- Execute routine local workspace tasks (backups, branch updates, migrations, and reindexing) directly via inline PowerShell commands or `.\.venv\Scripts\python.exe`. Do not hand these commands back to the user to run manually.
- Never inspect, read, print, or log secret or key files inside `var/`. You ARE authorized to run blind operational commands that back up, update, or reindex the local workspace without reading key contents.
- Exclude master keys, `.env*`, `.key`, and `.pem` files from any workspace backup (per `byok-and-security.md`), and report only exit codes, backup paths, timings, and document/chunk counts.

### Security
- Every tenant query is scoped by workspace. PostgreSQL row-level security is the second layer, never the only one.
- All vector access goes through the single vector-store module. Never call the Qdrant client elsewhere.
- A query on a spreadsheet runs only through `app/rag/table_sql.py` and `app/adapters/table_store.py`. Never open these files elsewhere to answer a question.
- Never log, return or commit API keys, tokens, passwords or document contents.
- Outbound calls to admin-supplied URLs go through the SSRF-safe client.
- Only fake or public data in tests, GitHub and voice test rooms.
- The GitHub repository is public. Never commit customer names, server addresses or internal notes.

### Product
- Text and voice share one answering pipeline. No separate grounding path for voice.
- No hardcoded industry logic, provider, model or voice names in business logic.
- Every user-facing string exists in English and Arabic. Layout works in LTR and RTL.
- Do not build v2 items. The list is in `TASKS.md`.

### Working method
- One phase per session. Phase 3 is split into parts 3A to 3D, each with its own session, branch and pull request. Stop at the end and wait for approval. The user merges.
- Adapters are chosen by environment variable. Business logic never checks which one is active.
- Schema changes need an Alembic migration that runs on both SQLite and PostgreSQL. A new tenant table uses `TenantMixin` and gets grants and a forced row-level security policy in the same migration.
- Use ORM statements for workspace data. Raw SQL skips the app's filter.
- Never report a check as passed unless it was run. Say what was not tested.
- Ask before adding a paid service or changing a locked decision.

## Commands

| Task | Command (PowerShell, project root) |
|---|---|
| Create environment | `py -3.12 -m venv .venv` (if not found, use the full path to Python 3.12) |
| Install backend | `.\.venv\Scripts\python.exe -m pip install -e ".\backend[dev]"` |
| Update database | `.\.venv\Scripts\python.exe -m alembic -c backend\alembic.ini upgrade head` |
| Create operator | `.\.venv\Scripts\python.exe -m app.cli create-operator you@example.com` |
| Rotate the master key | `.\.venv\Scripts\python.exe -m app.cli rotate-keys`, after the settings in `env.example` |
| Update saved documents | `$env:VR_EMBEDDING_BACKEND='local'; .\.venv\Scripts\python.exe -m app.cli reindex`, with the API stopped, after a change to cutting or to the search model. Add `--read-files` after a change to how PDF and Word files are read (D119) |
| Run API | `.\.venv\Scripts\python.exe -m uvicorn app.main:create_app --factory --port 8000` |
| Install the voice worker | `.\.venv\Scripts\python.exe -m pip install -e ".\backend[dev,voice]"` |
| Run LiveKit | `.\.tools\livekit\livekit-server.exe --dev --config backend\livekit-local.yaml` |
| Run the voice worker | `.\.venv\Scripts\python.exe -m app.voice.worker`, after the API |
| Backend tests | `.\.venv\Scripts\python.exe -m pytest backend` |
| Backend lint | `.\.venv\Scripts\python.exe -m ruff check backend` |
| Install frontend | `npm.cmd --prefix frontend install` |
| Run frontend | `npm.cmd --prefix frontend run dev`, then open http://127.0.0.1:3000 |
| Frontend checks | `npm.cmd --prefix frontend run lint`, `typecheck`, `test` or `build` |

- GitHub CLI is a portable copy at `%USERPROFILE%\tools\gh\bin\gh.exe`, not part of the project.
- Office policy blocks unsigned `.ps1` files. Call the `.venv` Python and `npm.cmd` directly. Never try to bypass the policy.
- Local emails are written to `var/outbox`. The links in them are how you set passwords and accept invitations.
- Settings are listed in `env.example`. The laptop needs none.
- Ports 8000 and 3000 may belong to another project on the laptop. For checks use 8100 and 3100, building the frontend with `VR_API_URL` set (see `env.example`, `MEMORY.md` B008).

## Directory map

Folders marked * arrive in a later phase.

| Path | Contents |
|---|---|
| `backend/app/api/` | HTTP routes |
| `backend/app/core/` | Settings, sign-in, workspace limits, encryption, key rotation, SSRF-safe client |
| `backend/app/db/` | Models, sessions, workspace scoping |
| `backend/app/adapters/` | Email, file storage, vector store, spreadsheet tables, OCR and the search model; queue later |
| `backend/app/providers/` | Provider adapters: connection test, model and voice lists, answers, OCR and speech |
| `backend/app/ingestion/` | Uploads, file checks, job leases, parsing, Excel and CSV tables, text quality, cutting into passages, reindex |
| `backend/app/rag/` | Search, queries on spreadsheets, grounding, the judge that checks every answer in strict mode, citations, and the asking service text and voice share |
| `backend/app/voice/` | The voice turn, speech backends, sessions and tokens, and the LiveKit worker |
| `backend/migrations/` | Alembic |
| `backend/tests/` | Tests and bilingual fixtures |
| `frontend/` | Next.js app; all text is in `lib/i18n.ts` |
| `infra/` * | Cloud-only container and server files |
| `.tools/` | The LiveKit server program and the HTTPS bridge to a local Ollama, never committed |
| `var/` | Local data, never committed; secret/key files never read (blind backup, update, and reindex allowed) |

## Where things are written down

- `ARCHITECTURE.md`: topology, schema, flows, locked decisions
- `TASKS.md`: phases, Definition of Done, v2 list
- `HANDOFF.md`: current state and next step
- `MEMORY.md`: append-only decision and bug log
- `.claude/rules/`: detailed rules that load for matching paths

## End of every phase

1. Run the phase's tests and record the results honestly.
2. Tick `TASKS.md`, rewrite `HANDOFF.md`, append to `MEMORY.md`.
3. Stop and wait for the user to `/clear`.
