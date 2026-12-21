# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-21
- **Phase:** 3D finished on branch `phase-3d-screen-scale-benchmark`, pull request #4 open, not merged. Waiting for the user's decision and merge
- **One mark failed:** `bge-m3` runs at 1.8 to 2.7 passages a second on a 4-vCPU runner, mark is 5 (D063, D064). Not changed. The `embedding benchmark` check is red because of this alone
- **Rule:** `AGENTS.md`, open source only. Approved 2026-12-21: `huggingface-hub` (Apache-2.0) and `numpy` with bundled CC0-1.0 parts, in `AGENTS.md` and D060

## Built in 3D
- Documents screen `/{locale}/workspaces/{id}/documents`, admins only (D058): upload with patient-data confirmation, page progress, paused and failed reasons, OCR estimate, approval and skip, low-confidence pages, replacement, download, deletion, stuck deletions, OCR model settings with the Gemini paid-plan confirmation. All error codes in English and Arabic, checked by `test_screen_texts.py`
- `GET .../documents` also returns `pages_read`, `ocr_waiting`, `ocr_low`, `ocr_approved` (D059). No schema change
- `LocalOnnxEmbedder` (`VR_EMBEDDING_BACKEND=local`), pinned files in `embedding_models.py`, `python -m app.cli fetch-embedding-model`. Optional extra `embed`
- `test_scale.py` + `scale.yml`; `test_benchmark.py` + `benchmark.yml`; both skipped locally unless `VR_SCALE=1` or `VR_BENCHMARK=1`

## Test results (all seen, not assumed)
| Check | Result |
|---|---|
| `checks` in Actions, PostgreSQL 17, commit `067409f` | 610 passed, 7 skipped; ruff, frontend lint, typecheck, build green |
| 1,000 pages, simulated OCR, 512 MB, Actions | **Passed.** Worker + parser peak 331 MB and 341 MB; `RLIMIT_DATA` 512 MB held (D064) |
| BGE-M3 quality, 40 facts | hit@5 1.0 in all four directions; en to ar hit@1 0.775 |
| BGE-M3 wiring on the real file | Outputs `token_embeddings`, `sentence_embedding`. Own output = CLS + L2 (cosine 1.0 with hand-made CLS). No prefixes |
| e5-base wiring | Output `last_hidden_state`; mean pooling, L2, `passage: ` and `query: ` |
| Truncation | Real tokenizer: 512 tokens, start 0 and end 2 kept; stand-in unit test checks mask length |
| BGE-M3 speed | **1.81 and 2.69 passages a second: below 5.** e5-base 6.3 and 9.4. BGE-M3 memory 2.1 GB |
| Roles | `test_staff_and_clients_are_refused_by_every_admin_route_not_just_hidden`: 12 routes x staff and client, all 403 (SQLite, laptop; Actions ran it on PostgreSQL) |
| Clean `next build` + fresh load, English and Arabic | No new console errors (two old 403s came from a mistaken build address, B008) |
| Laptop: `test_embeddings.py` 18 passed; full local suite last run before the final fixes (440 passed, 23 skipped) | Full suite not re-run locally after them; Actions ran it |

## Not tested
- Phone-sized window, a very long document list, a real provider through the screen, real scanned documents, real email
- Screen with PostgreSQL behind it (only the API tests ran there)
- BGE-M3 on a different CPU: the speed figure is one shared runner type
- A worker with the local backend and no model files: `ModelNotInstalled` makes the job fail after its tries

## Waiting on the user
- Decide on the speed mark (D064): accept slower BGE-M3, lower the mark with a reason, try a quantised file (needs a new download approval), or pick e5-base
- Read pull request #4, then merge (the user merges)

## Next step
Phase 4 in `TASKS.md` once 3D is merged and the embedding model is settled

## Know before starting
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project; use 3100 and 8100, and build the frontend with `VR_API_URL` set (B008)
- `var/` holds an operator, a workspace and three saved keys. Do not delete it
- Never run the benchmark on the laptop (about 3 GB)