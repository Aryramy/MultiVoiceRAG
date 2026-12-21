# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-21
- **Phase:** 3D code finished on branch `phase-3d-screen-scale-benchmark`, pull request #4 open, not merged
- **Waiting on GitHub Actions:** the `scale` run (1,000 pages) and the `embedding benchmark` run. Their numbers are NOT recorded yet
- **Rule:** `AGENTS.md`, open source only. New optional extra `embed`: `onnxruntime` (MIT), `tokenizers` (Apache-2.0), `numpy`; `tokenizers` also pulls in `huggingface-hub` (Apache-2.0), not in the plan (D060)

## Built in 3D
- Documents screen `/{locale}/workspaces/{id}/documents`, admins only (D058): upload with patient-data confirmation and progress, page progress, paused and failed reasons, OCR estimate and approval, skip, low-confidence pages, replacement, download, deletion of a document or unfinished version, stuck deletions, OCR model settings with the Gemini paid-plan confirmation. Link on the workspace page
- Every code in the old HANDOFF list, plus the codes the worker and upload can send, has English and Arabic text; `reason_*` texts exist where a code means something else as a sign-in error. `test_screen_texts.py` checks this
- `GET .../documents` also returns `pages_read`, `ocr_waiting`, `ocr_low`, `ocr_approved` (D059). No migration, no schema change
- `LocalOnnxEmbedder` (`VR_EMBEDDING_BACKEND=local`, BGE-M3, 1024 dimensions, provider `local`), pinned files and hashes in `embedding_models.py`, downloader `model_files.py`, `python -m app.cli fetch-embedding-model`
- `tests/test_scale.py` + `scale_worker.py`, workflow `scale.yml`; `tests/test_benchmark.py` + `benchmark_data.py`, workflow `benchmark.yml`

## Test results
| Check | Result |
|---|---|
| Backend tests on the laptop (SQLite) | 440 passed, 23 skipped (19 PostgreSQL, 1 Linux only, 1 live OCR, scale, benchmark) |
| Ruff check and format | Passed |
| Frontend lint (no warnings), typecheck, build | Passed |
| Scale test on the laptop, 40 pages | Passed (worker peak 134 MB on Windows; parser not measured there) |
| Screen in a browser, English and Arabic (RTL) | Upload, progress, OCR approval, replacement and deletion clicked through on a throwaway account; one bug found and fixed (B006) |
| `checks` workflow on PostgreSQL 17 | Not read yet when this was written: see pull request #4 |
| 1,000-page run in Actions, 512 MB | **Not run yet** |
| Embedding benchmark in Actions | **Not run yet** |

## Not tested
- Everything that only the two new workflows can show: Linux memory limit behaviour (`RLIMIT_DATA`), the real BGE-M3 output names (the code accepts `dense_vecs`, `sentence_embedding` or `last_hidden_state`), CPU speed
- The screen with PostgreSQL, a real provider, a very long list of documents, a phone-sized window, and staff or client accounts (they get a notice; the API refuses them)
- Real scanned documents, real email, an OpenAI-compatible server (still open from earlier)
- The browser console showed one error that came from live code reload while editing; a fresh load showed none new, but it was not re-checked after a clean build

## Waiting on the user
- Read pull request #4 and its two Actions-only runs, then merge (the user merges)
- Decide the embedding model once the benchmark numbers are in. Pass marks: hit@5 0.90 same language, 0.80 across, 5 passages a second (D063)

## Next step
1. Read the numbers from the `scale` and `embedding benchmark` runs on pull request #4. Record them in `MEMORY.md`, tick the two open boxes in `TASKS.md`, update the open choice in `ARCHITECTURE.md` section 9, fix anything that failed (a failed memory or quality mark is a result, not something to relax)
2. Then Phase 4 in `TASKS.md`, one phase per session

## Know before starting
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project; use 3100 and 8100 for checks (F010)
- The local database in `var/` holds an operator and a workspace with three saved keys. Do not delete `var/`
- The real model needs about 3 GB of RAM: never run the benchmark on the laptop
- A missing model folder raises `ModelNotInstalled` inside the worker; the job then fails after its attempts. Add a clear start-up check when the local backend is first used in a real deployment