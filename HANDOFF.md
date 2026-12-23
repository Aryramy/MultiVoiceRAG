# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-23
- **Phase:** 5C is half done on the branch `phase-5c-browser-voice`: the voice screen is built, and the user has spoken with it in both languages (F022), committed locally. Not pushed, no pull request yet
- **Open in 5C:** a decision on latency, which misses the target (F018); the pull request
- **Frozen (D084):** `zeroshot-base` at 0.60 / 0.20 with the D077 evidence thresholds. Unchanged in 5C
- **Rule:** `AGENTS.md`, open source only. New approved exception: FFmpeg inside the `livekit` package (D091)

## Built in 5C so far
- `frontend/components/voice-panel.tsx`, inside the chat page: start and end, hands-free, push-to-talk, stop, Arabic "beta" label
- `frontend/lib/voice-client.ts`: the only frontend file that uses LiveKit. `speech-detector.ts`: when speech starts and ends (D096, D097). `public/level-meter.js`: loudness, in the audio thread
- `npm test` for the detector, with Node's own test runner, also in GitHub Actions
- New package: `livekit-client` 2.26.3 and 16 it needs (D095). `Permissions-Policy` allows the microphone on this site only
- Backend: the worker keeps 0.8 s of sound from before speech starts (D097). Nothing else changed

## Test results
| Check | Result |
|---|---|
| Laptop, backend | ruff clean; 692 passed, 34 skipped (PostgreSQL, Linux, real models and the real LiveKit room). The room test passed on 2026-12-22, before D097; run it again |
| Laptop, frontend | lint, typecheck, build and 9 detector tests pass |
| Laptop, browser | Before D097: in the built-in browser with test tones, a real LiveKit server and simulated answers. English and Arabic questions, refusal, speaking over an answer (silent after 341 and 355 ms, detection included), stop (65 ms), noise only, blocked and missing microphone, worker stopped, no worker, phone width. One bug found and fixed (B011) |
| Real providers | Paid Gemini calls in a separate test workspace, invented documents. Latency per stage (F018), daily speech limit (F019), near-topic questions: 78 of 80 refused and one fair answer twice (F020) |
| Real conversation | The user, Chrome, headphones, English and Arabic: works; hands-free stopped by itself (B012), fixed and tried again |
| GitHub Actions | Not run on this branch |

## Not tested
- A noisy room, echo from loudspeakers and push-to-talk with a real voice; OpenAI and OpenRouter speech; latency with the real search and sentence check
- Other browsers, real phones, a restrictive network; more than one session at a time through real LiveKit
- The worker started by hand against `var/`: tests used their own database

## Waiting on the user
- How to handle the latency: faster models, a shorter pause, sentences released earlier (F012), or a new target
- `var/` still needs a backup, the migration and a reindex before use. Project rules stop Claude from reading it, so the user runs the backup

## Next Exact Task
Finish 5C on the same branch: the latency decision, then the real room test, the full checks and the pull request. The recorded near-topic replies need no run in GitHub Actions: the model refused them itself, and the one answer it gave is fair (F020). Paid calls beyond the approved $3 need a new approval.

## Know before starting
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project; use 3100 and 8100 and build the frontend with `VR_API_URL` set (B008). The worker then needs `VR_VOICE_API_URL=http://127.0.0.1:8100`
- `var/` holds an operator, a workspace and three saved keys. Do not delete it. Run the migration (now `0007`), then `python -m app.cli reindex`, before using it
- A Gemini key saved before 5A needs "Test" once, to list transcription models (D088)
- The real room test needs `VR_LIVEKIT_SERVER` set to the server's full path, and ports 7880 and 7882 free
- Never run the benchmark, `rag-eval` or the real models on the laptop. Do not retune against the held-out part
- The backend suite takes about 6 minutes in three parallel parts, each with its own `--basetemp`
- A red `benchmark` on an AMD runner is the CPU (D079): rerun the job
- `test_an_authenticator_code_works_once` can fail on a code-window turn (B010)
