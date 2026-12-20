# Handoff

Rewrite this file at the end of each session. Keep it under one page.

## Current state
- **Last updated:** 2026-12-20
- **Phase:** 2 finished. Phase 3 not started
- **Git:** `main` is pushed to github.com/Aryramy/MultiVoiceRAG, a public repository

## Built in Phase 2
- Keys encrypted per record, with master-key versions and `python -m app.cli rotate-keys`
- SSRF-safe client (`backend/app/core/safe_http.py`), used for every provider call
- Adapters for OpenAI, Gemini, OpenRouter and OpenAI-compatible: connection test, model and voice lists only
- Operator sets each workspace's allowed providers; admins manage keys, in English and Arabic

## Test results
| Check | Result |
|---|---|
| Backend tests on the laptop (SQLite) | 136 passed, 9 PostgreSQL tests skipped |
| GitHub Actions on `main`, PostgreSQL 17 and frontend build | Passed |
| SSRF attacks, leak scan for a test key, key rotation | Passed (automated) |
| Real connection: OpenAI, Gemini, OpenRouter | Each saved and listed models and voices |
| Key screen in the browser, both languages and phone width | Worked |

## Not tested
- **OpenAI-compatible: no real server or key.** Only the fake provider
- Private endpoints with a real local model server
- Rotation on a real deployment
- Any generation, speech-to-text or text-to-speech call
- That Gemini text models really transcribe: marked from their names
- Arabic wording, real email over SMTP, LiveKit access

## Waiting on the user
- Approval to start Phase 3
- OCR comparison needs Google and Azure accounts, which are paid services. No account or key exists yet; ask first

## Next step
Plan Phase 3 in `TASKS.md` and wait for approval. Build the upload checks first.

## Know before starting Phase 3
- A new tenant table needs `TenantMixin`, grants, a forced row-level security policy and rows in the `two` fixture of `test_isolation.py`. `0002_provider_keys.py` is the latest example.
- Model sorting is by name for OpenAI, Gemini and compatible servers. Confirm a model on first use.
- The laptop clock was about 5 minutes slow, so authenticator codes were rejected. Sync the clock, or use a recovery code.
- Another project on the laptop uses ports 3000 and 8000. This app ran on 3001 and 8001, with `VR_WEB_ORIGINS` and `VR_API_URL` set to match.
- Phase 7: servers must keep their clocks synchronised.
- The local database already has an operator and one workspace with three saved keys. Do not delete `var/`.
