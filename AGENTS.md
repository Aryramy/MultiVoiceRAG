# Agent rules

The single source of truth for the open-source rule and the core guardrails. Keep this file under 40 lines. `CLAUDE.md` has commands, the directory map and the working method.

## Open source only (decided 2026-12-21)
- Everything the platform is built from must be OSI-approved open source: tools, frameworks, libraries, databases, queues, models and copied code.
- Prefer permissive licenses: MIT, Apache-2.0, BSD, PSF, ISC, MPL-2.0.
- Only three paid outside APIs are allowed: OpenAI, Google Gemini and OpenRouter. Call them only through the provider adapters in `backend/app/providers/`.
- Never add, without the user's written approval:
  - proprietary SDKs or closed SaaS services
  - source-available licenses (SSPL, BSL, RSAL and similar)
  - copyleft (GPL, AGPL)
- Infrastructure targets: Valkey (BSD-3-Clause) for the queue, not Redis. SeaweedFS (Apache-2.0) behind the generic S3 interface for files and backups, with RustFS as the supported alternative. Self-hosted `livekit-server` (Apache-2.0) for voice, including on the laptop. No LiveKit Cloud.
- The `compatible` provider is for self-hosted open-source model servers only, such as vLLM or llama.cpp.
- Before adding any package, state its exact license and get approval. Approved exceptions: `sharp`/libvips (LGPL-3.0, unmodified, optional to Next.js), `caniuse-lite` (CC-BY-4.0 data) and the FFmpeg part inside the `livekit` Python package (LGPL-2.1 or later, unmodified, voice worker only; D091), and the weights of the Supertonic 3 speech model (OpenRAIL-M, not OSI-approved, local instances only: the hosted service refuses to start with it; D141).
- Development tools that do not ship with the platform are outside this rule: Windows, GitHub and its Actions, Claude Code.

## Core guardrails
- No Docker, WSL, admin rights or installers on the laptop. Everything runs from the project folder.
- Every tenant query is scoped by workspace. PostgreSQL row-level security is the second layer, never the only one.
- All vector access goes through `backend/app/adapters/vector_store.py`.
- Never log, return or commit keys, tokens, passwords or document text.
- Outbound calls to admin-supplied URLs go through the SSRF-safe client.
- Only fake or public data in tests, on GitHub and in any voice test room.
- The repository is public: no customer names, server addresses or internal notes.
- Text and voice share one answering pipeline.
- Every user-facing string exists in English and Arabic.
- Never report a check as passed unless it was run.
- Ask before adding a paid service or changing a locked decision in `ARCHITECTURE.md`.
