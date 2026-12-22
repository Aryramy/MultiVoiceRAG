# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-22
- **Phase:** 5C is half done on the branch `phase-5c-browser-voice`: the voice screen is built and committed locally. Not pushed, no pull request yet
- **Open in 5C:** real speech, latency and near-topic refusals. They cost money: ask first
- **Frozen (D084):** `zeroshot-base` at 0.60 / 0.20 with the D077 evidence thresholds. Unchanged in 5C
- **Rule:** `AGENTS.md`, open source only. New approved exception: FFmpeg inside the `livekit` package (D091)

## Built in 5C so far
- `frontend/components/voice-panel.tsx`, inside the chat page: start and end, hands-free, push-to-talk, stop, Arabic "beta" label
- `frontend/lib/voice-client.ts`: the only frontend file that uses LiveKit. `speech-detector.ts`: when speech starts and ends (D096). `public/level-meter.js`: loudness, in the audio thread
- `npm test` for the detector, with Node's own test runner, also in GitHub Actions
- New package: `livekit-client` 2.26.3 and 16 it needs (D095). `Permissions-Policy` allows the microphone on this site only
- No backend code changed

## Test results
| Check | Result |
|---|---|
| Laptop, backend | ruff clean; 693 passed, 33 skipped (PostgreSQL, Linux and real models), with the real LiveKit room |
| Laptop, frontend | lint, typecheck, build and 8 detector tests pass |
| Laptop, browser | In the built-in browser with test tones, a real LiveKit server and simulated answers. English and Arabic questions, refusal, speaking over an answer (silent after 341 and 355 ms, detection included), stop (65 ms), noise only, blocked and missing microphone, worker stopped, no worker, phone width. One bug found and fixed (B011) |
| GitHub Actions | Not run on this branch |

## Not tested
- A real microphone, real speech, real noise and echo from loudspeakers; real providers and real latency
- Other browsers, real phones, a restrictive network; more than one session at a time through real LiveKit
- The worker started by hand against `var/`: tests used their own database

## Waiting on the user
- Test calls that cost money, with the user's own keys: models, number of calls and estimated cost come first
- Before that, `var/` needs a backup, the migration and a reindex. Ask first

## Next Exact Task
Finish 5C on the same branch: propose models and cost; about 30 spoken questions per language for latency (from the real end of speech to the first sound; the 0.7 s pause and the worker's 0.2 s are part of it) and a conversation by the user in each language; about 20 near-topic questions per language, starting with the Northwind one in `TASKS.md`. The laptop's simulated checks cannot prove a refusal: record the real model's replies to invented documents, then run them through the real checks in GitHub Actions. No key goes to GitHub. Then the pull request.

## Know before starting
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project; use 3100 and 8100 and build the frontend with `VR_API_URL` set (B008). The worker then needs `VR_VOICE_API_URL=http://127.0.0.1:8100`
- `var/` holds an operator, a workspace and three saved keys. Do not delete it. Run the migration (now `0007`), then `python -m app.cli reindex`, before using it
- A Gemini key saved before 5A needs "Test" once, to list transcription models (D088)
- The real room test needs `VR_LIVEKIT_SERVER` set to the server's full path, and ports 7880 and 7882 free
- Never run the benchmark, `rag-eval` or the real models on the laptop. Do not retune against the held-out part
- The backend suite takes about 6 minutes in three parallel parts, each with its own `--basetemp`
- A red `benchmark` on an AMD runner is the CPU (D079): rerun the job
- `test_an_authenticator_code_works_once` can fail on a code-window turn (B010)
