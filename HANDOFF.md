# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-21
- **Phase:** 3B finished and merged (pull request #2, merge commit `fe2533a`). 3C not started
- **Git:** 3B is on `main`
- **New rule:** `AGENTS.md`, open source only (D036 to D040). Read it before adding anything

## Built in 3B
- `ingestion/parse_file.py`: PDF, DOCX, TXT and Markdown text, page by page, inside the sandbox
- `ingestion/quality.py`: unusable text is caught on the raw text: reversed Arabic, presentation forms, broken encoding, scans with little text
- `ingestion/normalize.py`: search text for documents and, later, questions
- `ingestion/chunking.py`: passages within a page, cut at sentences, with overlap
- `adapters/vector_store.py`: the only Qdrant code; workspace, role, visibility, searchable-version and saved-chunk filters, attempt-safe removal and dimension checks
- `adapters/embeddings.py`: `FakeEmbedder` and the embedding-space record
- `ingestion/worker.py`: resumable worker with an attempt limit. The API runs it, or run `python -m app.ingestion.worker`
- Docs: `AGENTS.md`; Valkey, SeaweedFS/RustFS and a local `livekit-server` in `ARCHITECTURE.md`, the rules and `TASKS.md`

## Test results
| Check | Result |
|---|---|
| Backend tests on the laptop (SQLite) | 306 passed, 20 skipped (19 PostgreSQL, 1 Linux only) |
| Backend lint and format (ruff) | Passed |
| Real worker process killed twice mid-file (`taskkill /F /T`), three runs | Passed each time; trees of 4 to 5 processes, nothing lost or doubled |
| Partly processed replacement never found; old version stays searchable | Passed |
| Qdrant and SQLite files deleted after every worker test | Passed |
| API start-up runs the worker; an upload becomes searchable | Passed |
| GitHub Actions with PostgreSQL 17 and the frontend build | Passed: 429 passed, 2 skipped (probably the two SQLite-only tests; the log gives no reasons) |

## Not tested
- The kill test and the API start-up test on PostgreSQL: they are SQLite only. The other worker tests passed on PostgreSQL in GitHub Actions
- Frontend checks: no frontend file changed
- A real server run of the API with the worker (covered by a start-up test only)
- Real-world PDF and Word files, and real Arabic PDFs: every sample is generated
- Headers, footers, footnotes and comments in DOCX: only the main text is read
- Arabic PDFs whose words are in the right order inside but the wrong order on the line
- The quality thresholds and normalisation against a real bilingual set, or by a fluent speaker
- A real embedding model: fake vectors only, until 3D
- Large files: memory and time for 1,000 pages are in 3D
- `livekit-server.exe` on the laptop (Phase 5)
- Still open from earlier: migration `0003` on the laptop's own database, PostgreSQL downgrade, real email, an OpenAI-compatible server

## Waiting on the user
- Approval to start 3C, in a new session from the updated `main`

## Next step
3C in `TASKS.md`: OCR interface, simulated and vision OCR, `strict_local_only`, OCR approval and cap, replacement and deletion. Show a short plan and wait for approval.

## Know before starting 3C
- Pages that need OCR are stored with `source='skipped'` and `quality` set to the reason. The job is `paused` with `ocr_needed`, and the version is `awaiting_ocr`. 3C must resume from those pages, not reparse the file.
- `NEEDS_OCR` in `quality.py` is the list of reasons. `blank` pages need nothing.
- `remove_version` in the vector store exists for deletion. Superseded versions keep their points until then.
- If a document's visibility can change, update its points' payload too (D046).
- `strict_local_only` is still not enforced. The fake embedder never calls out, but the real one in 3D may.
- The worker shares the API's one-file-at-a-time sandbox slot with uploads.
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project.
- The local database holds an operator and a workspace with three saved keys. Do not delete `var/`.
