# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-22
- **Phase:** 4B (sentence verification) on branch `phase-4b-sentence-verification`, pull request #6, **not merged; the user merges**. Phase 4 (#5) is merged (`9cc3e9f`)
- **Red on purpose:** `answer quality` fails on #6 until the entailment thresholds are frozen. No thresholds, marks or evidence values were changed
- **Rule:** `AGENTS.md`, open source only, weights and training data. No new packages

## Built in 4B
- `adapters/verifiers.py` and `verifier_models.py`: `VR_VERIFIER_BACKEND=simulated|local`, two pinned binary models (D081), `python -m app.cli fetch-verifier-model`; hosted requires `local`
- `rag/check.py`: one cited passage must pass both the cosine floor and entailment; errors stop the answer; untuned model refuses (D082)
- `rag-eval.yml`: one job per model; memory and latency (`test_verifier_cost.py`), ID lookups (`test_id_lookup.py`), entailment tuning on the tuning part; held-out only once frozen

## Test results (all seen)
| Check | Result |
|---|---|
| Laptop, `main` before the change | ruff clean, 571 passed, 30 skipped; frontend lint, typecheck, build clean |
| Laptop, branch | ruff clean, 593 passed, 32 skipped; frontend lint, typecheck, build clean |
| Laptop smoke run of the eval harness, fake models | Runs, both frozen and unfrozen paths; its numbers mean nothing |
| GitHub Actions on #6 | `checks`, `scale` pass; both models run (D083); `answer quality` red on purpose; `benchmark` slow on AMD (D079), rerun |

## Not tested
- Sentence-by-sentence scoring: added to the tests, result not yet read
- Any real language model; phone-sized window; voice; chat screen on PostgreSQL

## Waiting on the user
- Nothing yet. After the thresholds are frozen and the held-out run is seen: whether to apply the evidence thresholds of D077

## Next Exact Task
Finish Phase 4B: (1) after the user says the run is done, read `by_sentence` against `whole_passage` in both reports, with the proof tables and planted scores; (2) STOP: the user picks the model and thresholds (nothing is frozen, Auto-fix stays off); (3) then freeze, push, read the held-out result and decide D077. Do not lower any mark in D071.

## Know before starting
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project; use 3100 and 8100 and build the frontend with `VR_API_URL` set (B008)
- `var/` holds an operator, a workspace and three saved keys. Do not delete it. Search data there predates version 2: run `python -m app.cli reindex` first
- Never run the benchmark, `rag-eval` or the real models on the laptop
- A red `benchmark` on an AMD runner is the CPU (D079): rerun the job
- `test_an_authenticator_code_works_once` can fail on a code-window turn (B010)
