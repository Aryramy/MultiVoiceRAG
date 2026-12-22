# Handoff

Rewrite this file at the end of each session. Keep it under 80 lines.

## Current state
- **Last updated:** 2026-12-22
- **Phase:** 5B (LiveKit and the voice worker) is merged (#9, `27d65d2`). **5C has not started**
- **Not usable by people yet:** there is no microphone screen. It comes in 5C
- **Frozen (D084):** `zeroshot-base` at 0.60 / 0.20 with the D077 evidence thresholds. Unchanged in 5B
- **Rule:** `AGENTS.md`, open source only. New approved exception: FFmpeg inside the `livekit` package (D091)

## Built in 5B
- `voice/sessions.py`, migration `0007` (`voice_sessions`): one session for each member, 10 in total, 30 minutes at most; room tokens and the worker's session token
- `api/voice.py`: `POST` and `DELETE /voice/sessions` for members. `api/voice_worker.py`: taking sessions, and the WebSocket to `VoiceTurn`
- `voice/worker.py`: the worker process. `voice/livekit_room.py`: the only file that uses LiveKit. `voice/protocol.py`: the messages, for both sides
- `backend/livekit-local.yaml`, and a `voice` job in GitHub Actions
- New packages: `livekit` 1.4.0, `aiofiles`, `types-protobuf`, `websockets`. LiveKit server 1.14.1 is in `.tools/`, not committed

## Test results
| Check | Result |
|---|---|
| Laptop, backend | ruff clean; 682 passed, 33 skipped (PostgreSQL and real models). One guard test failed in the full run, was corrected and passed on its own |
| Laptop, real LiveKit room | Passed: question, answer and interruption. Sound stopped 78 ms after speaking over it in one run; server 56 MB, worker 91 MB |
| Laptop, frontend | lint, typecheck and build pass; one text added in both languages |
| GitHub Actions on `0925e89` | All 7 checks passed: backend with PostgreSQL (958 passed, 16 skipped), frontend, 1,000 pages, and a real LiveKit conversation on Linux (silent 28 ms after the interruption) |

## Not tested
- Real speech, real providers and real latency; a browser and its microphone; noise; a restrictive network
- More than one session at a time through real LiveKit
- The worker started by hand against `var/`: tests used their own database

## Waiting on the user
- For 5C: approve `livekit-client` (Apache-2.0, npm; check version, size and hash then), and test calls that cost money, with the user's own keys

## Next Exact Task
Start Phase 5C from `TASKS.md` on a new branch from `main`. The browser joins with the answer of `POST /voice/sessions`, sends `speech_start`, `speech_end` and `interrupt` on the `voice` topic, and shows what the worker tells it (`voice/protocol.py`). These codes then need texts in both languages: `voice_not_set_up`, `audio_too_long`, `voice_not_supported`, `speech_not_available`, `speech_model_unavailable`.

## Know before starting
- GitHub CLI: `& "$env:USERPROFILE\tools\gh\bin\gh.exe"`. Ports 3000 and 8000 belong to another project; use 3100 and 8100 and build the frontend with `VR_API_URL` set (B008). The worker then needs `VR_VOICE_API_URL=http://127.0.0.1:8100`
- `var/` holds an operator, a workspace and three saved keys. Do not delete it. Run the migration (now `0007`), then `python -m app.cli reindex`, before using it
- A Gemini key saved before 5A needs "Test" once, to list transcription models (D088)
- The real room test needs `VR_LIVEKIT_SERVER` set to the server's full path, and ports 7880 and 7882 free
- Never run the benchmark, `rag-eval` or the real models on the laptop. Do not retune against the held-out part
- The backend suite takes about 6 minutes in three parallel parts, each with its own `--basetemp`
- A red `benchmark` on an AMD runner is the CPU (D079): rerun the job
- `test_an_authenticator_code_works_once` can fail on a code-window turn (B010)
