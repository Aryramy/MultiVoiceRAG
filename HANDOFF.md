# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-22
- **Phase:** 4B (sentence verification) on branch `phase-4b-sentence-verification`, pull request #6, **not merged; the user merges**. Phase 4 (#5) is merged (`9cc3e9f`)
- **Frozen (D084):** `zeroshot-base` at 0.60 / 0.20 with the D077 evidence thresholds; sentence-by-sentence fallback. The held-out result is not yet read
- **Rule:** `AGENTS.md`, open source only, weights and training data. No new packages

## Built in 4B
- `adapters/verifiers.py` and `verifier_models.py`: `VR_VERIFIER_BACKEND=simulated|local`, two pinned binary models (D081), `python -m app.cli fetch-verifier-model`; hosted requires `local`
- `rag/check.py`: one cited passage must pass both the cosine floor and entailment; errors stop the answer; untuned model refuses (D082)
- `rag-eval.yml`: one job per model; memory and latency (`test_verifier_cost.py`), ID lookups (`test_id_lookup.py`), entailment tuning on the tuning part; held-out only once frozen

## Test results
| Check | Result |
|---|---|
| Laptop, branch | ruff clean; 596 passed, 33 skipped; frontend untouched since its clean run |
| GitHub Actions before the freeze | `checks`, `scale` pass; `benchmark` below 1.5 passages/s on AMD 9V74 and Intel 6975P-C |
| Held-out part with frozen values | Not read yet |

## Not tested
- Any real language model; phone-sized window; voice; chat screen on PostgreSQL
- The time of the fallback path with the real model, batched as it now is

## Waiting on the user
- Nothing until the run finishes. Auto-fix stays off; the user pings

## Next Exact Task
(1) Read the held-out result and the fallback times; report English, Arabic and cross-language apart. **Do not tune anything against the held-out part**; if a mark fails, report it and stop. (2) The `benchmark` speed mark now fails on an Intel CPU too, so D079 does not explain it: look into it, do not lower the mark. (3) Tick `TASKS.md`, rewrite this file.

## Know before starting
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project; use 3100 and 8100 and build the frontend with `VR_API_URL` set (B008)
- `var/` holds an operator, a workspace and three saved keys. Do not delete it. Search data there predates version 2: run `python -m app.cli reindex` first
- Never run the benchmark, `rag-eval` or the real models on the laptop
- A red `benchmark` on an AMD runner is the CPU (D079): rerun the job
- `test_an_authenticator_code_works_once` can fail on a code-window turn (B010)
