# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-22
- **Phase:** 5A (speech and one answering service) is merged (#7, `b7a1dd5`). **5B has not started**
- **Plan:** Phase 5 is split into 5A, 5B and 5C (D086). Voice cannot be used yet: there is no LiveKit, worker or microphone screen
- **Frozen (D084):** `zeroshot-base` at 0.60 / 0.20 with the D077 evidence thresholds. Unchanged in 5A
- **Rule:** `AGENTS.md`, open source only. No new packages and no downloads in 5A

## Built in 5A
- `providers/speech.py`: speech-to-text for all four providers, text-to-speech for all but OpenAI (D087, D088). `VR_SPEECH_BACKEND=simulated|provider`; hosted requires `provider`
- `rag/answering.py`: saving the question and the answer, shared by text and voice. `api/chat.py` now uses it
- `voice/turn.py`: `VoiceTurn.run(pcm)` gives events (heard, sentence, audio, done); the player calls `played(n)` and `interrupt()` (D090)
- `voice/speech.py` (backends), `voice/realtime.py` (interface only)
- `api/voice.py`, migration `0006` (`voice_settings`, `messages.interrupted`), and the "Voice models" section on the workspace page

## Test results
| Check | Result |
|---|---|
| Laptop, backend | ruff clean; 654 passed, 33 skipped (PostgreSQL and real models) |
| Laptop, frontend | lint, typecheck and build pass |
| Browser, ports 8100 and 3100 | Voice settings saved in English, shown in Arabic (RTL); the "cut short" note shows in chat |
| GitHub Actions on `cac4dcd` | All 6 checks passed: backend with PostgreSQL, frontend, answer quality, 1,000 pages |

## Not tested
- Any real speech provider: requests follow the providers' documentation and were checked against fakes only
- Real speech, real latency, noise, interruption over a network; a phone-sized window

## Waiting on the user
- For 5B: approve downloading `livekit-server` 1.14.1 and the Python package `livekit` 1.4.0 (both Apache-2.0)
- For 5C: approve test calls that cost money, with the user's own keys

## Next Exact Task
Start Phase 5B from `TASKS.md` on a new branch from `main`: ask for the downloads first, then short-lived workspace tokens, the API connection to `VoiceTurn`, and the worker. The error codes the turn can send (`voice_not_set_up`, `audio_too_long`, `voice_not_supported`, `speech_not_available`, `speech_model_unavailable`) need texts in both languages when a screen first shows them.

## Know before starting
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project; use 3100 and 8100 and build the frontend with `VR_API_URL` set (B008)
- `var/` holds an operator, a workspace and three saved keys. Do not delete it. Run the migration, then `python -m app.cli reindex`, before using it
- A Gemini key saved before 5A needs "Test" once, to list transcription models (D088)
- Never run the benchmark, `rag-eval` or the real models on the laptop. Do not retune against the held-out part
- The backend suite takes about 4 minutes in three parallel parts, each with its own `--basetemp`
- A red `benchmark` on an AMD runner is the CPU (D079): rerun the job
- `test_an_authenticator_code_works_once` can fail on a code-window turn (B010)
