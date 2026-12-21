# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-21
- **Phase:** 3C finished and merged (pull request #3, merge commit `9122115`). 3D not started
- **Git:** 3C is on `main`
- **Rule:** `AGENTS.md`, open source only. 3C added no package

## Built in 3C
- `providers/gate.py`: the only way to get a `Permit`; checks `strict_local_only` and allowed providers on every outside call, key tests included
- `core/safe_http.py`: POST, never sent twice. `providers/vision.py`: one image to OpenAI, Gemini or OpenRouter with a strict JSON schema and per-model settings that step down when refused
- `adapters/ocr.py`: `OCRProvider`, `SimulatedOCR` (default), `VisionLLMOCRAdapter` (`VR_OCR_BACKEND=vision`, required when hosted)
- `ingestion/render_page.py`: draws one PDF page in the sandbox as a greyscale PNG
- `ingestion/ocr_plan.py`: estimate, approval with reservation, decline, usage and refunds. `api/ocr.py`: the OCR model, Gemini paid-tier confirmation
- `ingestion/worker.py`: OCR pass, one waiting page at a time, cached, billed, resumable, stopped by deletion or strict mode
- `ingestion/deletion.py` and `api/documents.py`: replacement, downloads, deletion through the ledger, `replay-deletions`
- Operator panel: strict mode switch and OCR pages per month. "Reads images" capability label
- Migration `0004`: page OCR result, job OCR fields, paid-tier flag, one ledger entry per target

## Test results
| Check | Result |
|---|---|
| Backend tests on the laptop (SQLite) | 404 passed, 21 skipped (19 PostgreSQL, 1 Linux only, 1 live OCR) |
| Backend lint and format (ruff) | Passed |
| Frontend lint, typecheck and build | Passed |
| Migration 0004 up, down and up on SQLite | Passed |
| Live OCR, synthetic Arabic scans, 8 models with saved keys | Ran; results in `MEMORY.md` D057 |
| GitHub Actions with PostgreSQL 17 and the frontend build (pull request #3) | Passed: 568 passed, 4 skipped (probably the live OCR test on both databases and two SQLite-only tests; the log gives no reasons) |

## Not tested
- Migration 0004's downgrade on PostgreSQL (Actions runs the upgrade only), and the upgrade on the laptop's own database
- OCR approval, replacement, download and deletion in a browser: there is no documents screen until 3D (API only)
- The operator panel changes in a browser: lint, typecheck and build only
- Real scanned documents: the live pages are synthetic and clean
- OCR with a self-hosted vision server: OCR is limited to OpenAI, Gemini and OpenRouter
- Deleting backups within 30 days (Phase 7), and the ledger copy outside backups
- Still open from earlier: real email, an OpenAI-compatible server, a real embedding model

## Waiting on the user
- Approval to start 3D, in a new session from the updated `main`

## Next step
3D in `TASKS.md`: documents screen in English and Arabic (upload, progress, OCR estimate and approval, replacement, download, deletion), embedding benchmark, the 1,000-page run. Show a short plan and wait for approval.

## Know before starting 3D
- API for the screen: `GET .../documents/{id}/versions/{vid}/ocr` (estimate), `POST .../ocr/approve` with `expected_pages`, `POST .../ocr/skip`, `POST .../documents/{id}/versions` (replace), `GET .../documents/{id}/file`, `DELETE` on a document or an unfinished version, `GET .../documents/deletions`
- Error codes the screen must translate: `strict_local_only`, `provider_not_allowed`, `ocr_not_set_up`, `ocr_allowance_exceeded`, `ocr_allowance_used`, `estimate_changed`, `ocr_not_possible`, `gemini_paid_tier_required`, `model_cannot_read_images`, `model_unavailable`, `no_key`, `replacement_in_progress`, `version_is_searchable`
- `Estimate.low_confidence_pages` lists pages to show the admin. Every model in D057 said `high`, so do not trust confidence alone
- A real embedder in 3D is an outside call only if it uses a provider; then it must take a `Permit`
- The OCR live test: `$env:VR_LIVE_OCR = "1"`, then pytest with `-m live -s` on `backend\tests\test_live_ocr.py`
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project
- The local database holds an operator and a workspace with three saved keys. Do not delete `var/`
