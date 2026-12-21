# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-21
- **Phase:** 4 (text RAG) built on branch `phase-4-text-rag`, pull request #5, **not merged; the user merges**. Phase 3D (#4) is merged
- **Open on purpose:** the `answer quality` check is red on #5. Cross-language misleading is 0.50 against the agreed 0.90 (n=2), and the frozen BGE-M3 thresholds are still the untuned starting values. Neither is hidden or lowered; Phase 4B (pull request #6) closes them (D076, D077, D080)
- **Rule:** `AGENTS.md`, open source only, weights and training data. No new packages in Phase 4

## Built in 4
- Search: per-workspace collections, dense plus sparse IDF vectors, **fused by score** (cosine plus a keyword boost of at most 0.10, `fuse()`, D075); `python -m app.cli reindex` (also `reindex(workspace_id=...)`)
- Pipeline `rag/pipeline.py`, shared by text now and voice in Phase 5: length, language, greeting, quota, settings, strict-local and Gemini paid-plan gate, search, evidence check, injection filter, streamed generation, a sentence check per sentence (structural, cosine, support), stop at the first failure
- Answer models: OpenAI, OpenRouter, OpenAI-compatible, Gemini streaming through the SSRF-safe client. `VR_ANSWER_BACKEND=simulated` locally
- Tables, migration 0005 (forced RLS), API `/api/workspaces/{id}/chat/...`, retention sweep, reports
- Screens: chat for every role, answer-model settings for admins, English and Arabic
- `tests/rag_set.py` (90 invented items) and `test_rag_eval.py` + `rag-eval.yml`: grid search on 60%, marks on 40%, plus read-only diagnostics (ranking comparison, refusal margins, per-item ranks)

## Test results (all seen, not assumed)
| Check | Result |
|---|---|
| Laptop (Windows, SQLite), commit `d6103d7` | 571 passed, 30 skipped; ruff clean |
| Frontend lint, typecheck, build; browser check on 8100 and 3100 | Clean; English and Arabic answers, citations, refusal, report, right-to-left |
| Actions `d6103d7`: `checks` backend (PostgreSQL 17, push and PR), frontend, `scale` | Pass |
| Actions `d6103d7`: `benchmark` | Pass on an Intel Xeon 6973P-C (BGE-M3 2.54 passages/s, query p50 63 ms) |
| Actions `487681e` (docs only): all same as `d6103d7`, except `benchmark` | First draw: **fail**, AMD EPYC 7763, BGE-M3 1.36 passages/s (guard 1.5). Rerun of the job: pass, Intel Xeon Platinum 8573C, 2.33. Failures follow AMD runners, not the code (D079) |
| Actions `d6103d7`: `answer quality` | **Fail** (open, see above) |
| hit@5 cross, held-out / all | Old rank fusion 4/8, 10/21; **score fusion 8/8, 21/21**; dense only 8/8, 21/21. en and ar 100% in all |
| Held-out marks, frozen thresholds | ar answered 0.60, ar cited 0.60, ar wrongly stopped 0.40, cross answered 0.50, cross cited 0.50, cross misleading 0.50 fail. Unanswerable 1.00 each. Planted sent, injections followed, visibility leaks 0 |
| Held-out marks, tuned thresholds (not applied) | Only cross misleading 0.50 fails. Tuned: dense 0.45, with words 0.45, coverage 0.67, meaning 0.45 and 0.45 cross, support 0.8 |
| Refusal margins (D078) | No cosine threshold separates refused from answerable except Arabic unanswerable on meaning (+0.104). Refusals rest on structural, support and evidence checks |
| Benchmark variance (D079) | Both failures (1.21 and 1.36 passages/s) were AMD EPYC runners; all three passes were Intel Xeon. Floor 1.5 unchanged. Every push reruns it: rerun the job if it is red on AMD |

## Not tested
- Any real language model: browser answers were simulated, the eval uses a scripted writer
- Same-language exact rare-term (ID) lookups at scale: only unit tests cover the fusion
- Entailment: the check measures topic, not truth (D069, D076); `hotel-mislead-ar` 0.6642 is sent
- Phone-sized window, voice path, chat screen on PostgreSQL, reindex on a real old collection

## Waiting on the user
- Merge pull request #5 (knowing `answer quality` is red on purpose), then open a new session for Phase 4B

## Next Exact Task
**Phase 4B, pull request #6, branch from the merged `main`:** (1) choose a commercially clean multilingual NLI model, checking the licence of the weights and the training data; the `mDeBERTa-v3-base-xnli-multilingual-nli-2mil7` model was rejected because its training data is CC-BY-NC (D080); show the user the exact repository, revision, file sizes, SHA-256 and licences and wait for approval before any download; (2) build the pluggable verifier (simulated on the laptop, local ONNX in CI), paired with the structural checks and cosine floor, no new Python packages; (3) tune and freeze its thresholds on the tuning part, then apply the evidence thresholds of D077; (4) measure memory beside BGE-M3 (about 2.0 GB) and per-sentence p50 and p95 latency; (5) add a same-language ID-lookup set. Do not lower any mark in D071.

## Know before starting
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project; use 3100 and 8100 and build the frontend with `VR_API_URL` set (B008, F010, F011)
- `var/` holds an operator, a workspace and three saved keys. Do not delete it. Any search data in it predates version 2: run `python -m app.cli reindex` before asking questions there
- Never run the benchmark or `rag-eval` on the laptop (about 3 GB). `rag-eval` prints its tables in the Actions summary and the full JSON in the log
- `test_an_authenticator_code_works_once` can fail on a code-window turn (B010)
