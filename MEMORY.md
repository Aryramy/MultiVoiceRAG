# Decision and bug log

Append only. Add new entries at the end. If a decision changes, add an entry that names the one it replaces.

**Decision format:** what was decided, why, and what it replaces.
**Bug format:** symptom, cause, fix, and the test that now covers it.

---

## 2026-12-20: Decisions from the specification interview

- **D001 Keys:** workspace admins supply provider keys; no platform fallback. Avoids carrying customers' AI bills and abuse risk.
- **D002 Local models:** local or self-hosted deployments only. A cloud server cannot safely reach a customer's laptop.
- **D003 Patient data:** prohibited in v1. A disclaimer does not make processing lawful.
- **D004 OCR:** managed and paid by the platform, with caps. The exception to D001, because Arabic scans need consistent quality.
- **D005 Voice:** cascaded only. Realtime speech cannot be checked before the user hears it.
- **D006 Users:** signed-in only, so strangers cannot spend a customer's budget.
- **D007 Embeddings:** one self-hosted model, so changing an LLM key never forces re-indexing.
- **D008 Grounding:** check each sentence. Checking the full answer is too slow for voice.
- **D009 Hosting:** own servers for everything. Replaces an earlier managed-platform choice that did not suit self-hosted LiveKit.
- **D010 Files and backups:** managed bucket. Backups stored on the server they protect are lost with it.
- **D011 Arabic voice:** beta until a fluent reviewer signs off. Nobody is available yet.
- **D012 Roles:** admin, staff and client. Without separate client and staff roles, `public` and `internal` mean the same thing.
- **D013 Retention:** no audio, 90-day transcripts, deletion ledger replayed after restores.
- **D014 Laptop:** no admin rights and no Docker. SQLite, embedded Qdrant and an in-process worker locally. Replaces the earlier plan for PostgreSQL in Docker.
- **D015 Isolation tests:** row-level security is tested on PostgreSQL in GitHub Actions, because SQLite does not support it.
- **D016 Voice development:** LiveKit Cloud test project; production stays self-hosted.
- **D017 File exclusions:** `.claudeignore` exists at the user's request but is not a documented Claude Code feature. `permissions.deny` in `.claude/settings.json` is the documented control.

## 2026-12-20: Laptop facts

- Python 3.12 (installed through uv), 3.13 and 3.14; Node 26; Git. The `uv` command is not on the PATH. Use Python 3.12.
- 16 GB RAM with about 2 GB free when checked.

## 2026-12-20: Phase 1

- **D018 Sign-in library:** fastapi-users, with pyotp for authenticator codes. It stores sessions in our own database and handles password hashing and reset links. It has no two-step sign-in, so that part is ours and is tested.
- **D019 Session tokens:** only a hash is stored, so a leaked database cannot be used to sign in.
- **D020 One-time links:** the token follows `#`, so browsers do not send it to servers or write it to access logs.
- **D021 Operator:** can create workspaces and see their names, but is not a member and cannot open them.
- **B001 Connection held during sign-in:** the attempt limiter left a transaction open, so one request could hold a connection while its background email job needed another. It now commits before continuing. Found by running the API tests on PGlite, which allows one transaction at a time.
- **F001 Script policy:** office policy blocks unsigned `.ps1` files. Use Python or `npm.cmd`, and do not try to bypass it.
- **F002 PGlite:** real PostgreSQL in WebAssembly, so row-level security can be checked on the laptop without an installer. It has one shared session and no real logins, so GitHub Actions remains the official check. It is not part of the project.
- **D022 Public repository:** the code is at github.com/Aryramy/MultiVoiceRAG and is public by the user's choice. Replaces the private repository in the approved plan. Never commit customer names, real data, server addresses or internal notes.
- **C001 Isolation checks proven:** on 2026-12-20 a branch with both isolation layers broken failed in GitHub Actions, while `main` passed. The branch was deleted.

## 2026-12-20: Phase 2

- **D023 Allowed providers:** set by the operator, seen by admins. It limits where customer data is sent. Empty means all.
- **D024 Local model servers:** HTTPS only, also when private endpoints are allowed. Plain HTTP was offered and not chosen.
- **D025 Keys:** one per provider per workspace, saved only if its connection test passes. The nonce is stored inside the encrypted value.
- **D026 Rotation:** `VR_MASTER_KEY_VERSION` and `VR_PREVIOUS_MASTER_KEYS`, then `rotate-keys`. It goes one workspace at a time, so row-level security stays on. Old database backups still need the old key.
- **D027 Adapters:** plain HTTPS calls through the SSRF-safe client, no provider SDKs. Only our own error codes are stored or shown, because provider messages can echo keys.
- **B002 Gemini model sorting:** image, music, video and agent models showed as language models and speech-to-text, because the list marks them all `generateContent`. They are now excluded by name. Found on the first real key; `test_gemini_models_are_sorted_by_purpose` covers it.
- **F003 Laptop clock:** about 5 minutes slow on this date, so correct authenticator codes were rejected. Check the clock before debugging two-step sign-in.

## 2026-12-20: Phase 3A

- **D028 OCR:** the workspace's own vision-capable provider, behind a replaceable interface. Replaces D004 and the planned comparison of Google Document AI and Azure. No new accounts; the page cap now limits the customer's spending.
- **D029 Phase 3 in four parts:** 3A to 3D, one session, branch and pull request each. Replaces committing straight to `main` for this phase.
- **D030 `strict_local_only`:** on the workspace, not in the OCR settings, because it covers every outside AI call. Only the operator can change workspace rows. Stored now, enforced from 3C; there is no switch for it until it works.
- **D031 OCR temperature:** follows each model's recommendation. Models that reject `temperature=0` are not refused; they use the default, low thinking effort and the strict schema.
- **D032 Gemini free tier:** public or synthetic pages only, because Google may use free-tier content to improve its products.
- **D033 Upload reservation:** single use, even after a failed or interrupted upload. Only a file declared too large before any data arrives leaves it usable.
- **D034 Lease clock:** the database's clock, not the worker's. PostgreSQL uses `clock_timestamp()`, because `now()` stands still during a transaction.
- **D035 Protected PDFs:** refused even when they open without a password, because the restrictions are the owner's instruction.
- **B003 Rollback and the signed-in user:** an admin removed during their own upload caused a server error instead of a refusal, because a rollback expires loaded objects. `Access.user_id` is now kept separately. `test_admin_who_loses_the_role_meanwhile_cannot_finish` covers it.
- **F004 Python in `.venv` on Windows:** it starts the real Python as a child process. Measure and stop the whole process tree, or the wrong process is watched.
- **C002 Upload memory:** a 200 MB upload to a real local server raised API memory from 94 to 104 MB; the check process peaked at 42 MB.
- **F005 GitHub CLI:** a portable copy of `gh` sits in `%USERPROFILE%\tools\gh`, added to the user `PATH`, because the laptop allows no installers. The user approved this on 2026-12-20 and signed in with a device code. It lets the app track pull requests.

## 2026-12-21: Open-source rule

- **D036 Open source only:** everything the platform is built from is OSI-approved open source, preferring permissive licenses. The only outside APIs are OpenAI, Google Gemini and OpenRouter, behind the provider adapters. Proprietary SDKs, closed SaaS, source-available and GPL/AGPL code need the user's written approval. `AGENTS.md` holds the rule. Development tools that do not ship with the platform (Windows, GitHub and its Actions, Claude Code) are outside it.
- **D037 Files and backups:** self-hosted S3-compatible storage behind a generic S3 interface: SeaweedFS (Apache-2.0) first, RustFS (Apache-2.0) supported. Replaces D010's managed bucket. D010's reason still holds, so backups go to a different server from the one they protect.
- **D038 Queue:** Valkey (BSD-3-Clause) instead of Redis.
- **D039 Voice development:** a local self-hosted `livekit-server.exe --dev` (Apache-2.0), with no LiveKit Cloud exception. Replaces D016. The user says it runs without Docker or admin rights; that has not been tried on the laptop yet. Downloading it needs approval in Phase 5.
- **D040 License exceptions:** `sharp`/libvips (LGPL-3.0-or-later; optional to Next.js, unmodified; Phase 7 may drop it by turning image optimisation off) and `caniuse-lite` (CC-BY-4.0 data). On 2026-12-21 every other Python and npm package was permissive: MIT, BSD, Apache-2.0, ISC, PSF, MPL-2.0 or Unlicense.

## 2026-12-21: Phase 3B

- **D041 Text pages:** DOCX, TXT and Markdown are cut into pages of about 4,000 characters at line or word breaks. The page size grows for long texts so the count stays within 1,000. The cut depends only on the text, so every parser call agrees.
- **D042 TXT encodings:** UTF-8, with or without a marker, and UTF-16 with a marker. Anything else is refused as `text_encoding`, never guessed as Windows-1256.
- **D043 Quality before normalising:** quality is judged on raw text, because NFKC hides presentation forms. Unusable pages are kept as `skipped` without passages. The whole file is processed first, so 3C can estimate every OCR page at once. Then the job pauses with `ocr_needed` and the version waits in `awaiting_ocr`.
- **D044 Normalisation:** NFKC, diacritics, tatweel, alef forms, Arabic-Indic and Persian digits, case and invisible marks. ة/ه, ى/ي, ؤ/و and ئ/ي stay apart, because merging them changes meaning.
- **D045 Passages:** at most 700 characters with 120 of overlap, cut at sentences (Arabic punctuation included; decimals are not cut). They are kept small because Arabic needs two to three times more tokens.
- **D046 Search filters:** the vector module takes searchable versions in the embedding space, with allowed visibility, from the database, filters Qdrant on workspace, version and visibility, and then keeps only points that match a saved chunk. So points left by crashed attempts are never returned. Visibility is in the point payload as well, so any later visibility change must update the points too.
- **D047 Attempts:** at most 3 claims per job, crashes included, then `too_many_attempts`. A parser timeout, memory overrun or crash fails the job at once with `file_too_complex`.
- **D048 Embeddings:** `FakeEmbedder` (64 dimensions, hashed words) is the only backend until 3D. Embedding spaces are recorded on first use.
- **B004 Reversed-Arabic check:** the first version took ordinary words ending in لا (أولا, مثلا) for the reversed article and flagged correct text. It now trusts ة/ى at the start of a word first, and uses the article only as a clear tie-breaker. `test_ordinary_words_ending_in_la_are_not_taken_for_reversed_text` covers it. A text with no ة, ى or article can still pass unnoticed.
- **F006 PDFium and Arabic:** PDFium returns Arabic in reading order when it was drawn right to left, as real PDFs do, and backwards when it was drawn in reading order. `samples.text_pdf` builds both, using a font with a text map and no glyphs.
- **F007 Async fixtures:** preparing a database runs its own event loop, so it cannot happen inside an async fixture. `own_database` is a plain fixture for that reason.
- **C003 Kill test:** on 2026-12-21, three runs each killed the worker twice mid-file (at pages 5 and 11) with `taskkill /F /T`. The process trees held 4 to 5 processes each time, so a sandbox parser was running. Pages, passages and vectors matched an uninterrupted run exactly.

## 2026-12-21: Phase 3C

- **D049 Provider gate:** every outside AI call needs a `Permit` that only `providers/gate.py` can make, after checking `strict_local_only` and the allowed providers. The OpenAI-compatible server counts as self-hosted, so strict mode allows it. A source-scan test keeps request sending inside `providers/`.
- **D050 Strict mode blocks key saves and tests too** (user, 2026-12-21), because a test sends the key to the provider. Refusals by the gate are 403; other key problems stay 409 or 422. The operator switches it in `PATCH /api/operator/workspaces/{id}`, audited.
- **D051 Gemini for OCR:** the admin must confirm the key is on a paid tier (user, 2026-12-21). Stored in `ocr_settings.paid_tier_confirmed` and audited separately.
- **D052 Replacement keeps the title** (user, 2026-12-21). Only one replacement may be on its way per document (409 `replacement_in_progress`). The replaced version goes through the deletion ledger.
- **D053 OCR settings per model:** OpenAI reasoning models (`gpt-5`, `o1`, `o3`, `o4`) get the default temperature and `reasoning_effort: low`; Gemini 3 gets `thinkingLevel: low`; Gemini 2.5 gets temperature 0 and a 512-token thinking budget; others get temperature 0. OpenRouter asks for `require_parameters` and `data_collection: deny`. A 400, 404 or 422 that names a setting retries with the next simpler settings, remembered per model for the process.
- **D054 OCR billing:** the allowance is reserved at approval, moved from reserved to used page by page, and returned on pause, failure or deletion. A page counts once the provider answered, even if unreadable. Cached pages are free. The approval must name the page count shown, or it fails with `estimate_changed`.
- **D055 OCR attempts:** claims after approval are counted from `attempts_at_approval`, so a long text pass does not use up the OCR pass. Vector attempt numbers keep rising.
- **D056 Deletion ledger:** one entry per target. Versions first, then the document. A running job is waited for, not killed; the worker stops before its next batch or page. 8 tries with waits of 1 to 128 minutes (about 4 hours), then `stuck`. `replay-deletions` repeats every entry after a restore.
- **D057 Vision models on synthetic Arabic scans** (2026-12-21; one paragraph page with Western and Arabic-Indic digits, one ruled 3-column table; character error rate on the paragraph):

  | Provider and model | Paragraph CER | Table |
  |---|---|---|
  | Gemini `gemini-3.5-flash` | 0.000 | exact |
  | Gemini `gemini-3.5-flash-lite` | 0.018 | exact |
  | OpenAI `gpt-5.4-mini` | 0.014 (Arabic-Indic digits turned Western) | exact |
  | OpenAI `gpt-4.1-mini` | 0.023 (same) | no Markdown table, plain lines |
  | OpenRouter `google/gemma-3-27b-it` | 0.018 | exact |
  | OpenRouter `meta-llama/llama-4-maverick` | 0.023 | 4 of 5 rows (كثف for كشف) |
  | OpenRouter `mistralai/mistral-small-3.2-24b-instruct` | 0.054 (150 read as 10, words changed) | columns reversed |
  | Gemini `gemini-2.5-flash` | not run: `model_unavailable` | |

  Suggested defaults: `gemini-3.5-flash`, `gpt-5.4-mini`, and `gemma-3-27b-it` on OpenRouter (open weights, so it could be self-hosted later). Avoid `mistral-small-3.2`: it changed a price while reporting `high` confidence. Every model said `high` on every page, so confidence alone does not catch errors. Synthetic pages are clean; repeat with real public scans in Phase 7. Run with `VR_LIVE_OCR=1` and `-m live`.
- **B005 Models listed but not served:** Google lists `gemini-2.5-flash` for the key but answers 404 "no longer available to new users". A 404 that is not about images or settings is now `model_unavailable`, which pauses at once instead of retrying.
- **F008 Synthetic Arabic scans:** PDFium places glyphs but does not join Arabic letters. `test_live_ocr.py` shapes the text into presentation forms from `unicodedata`, lays it out right to left with Arial, draws it, and keeps only the picture. No new package.
- **F009 Same PDF bytes:** each new PDFium document gets its own ID, so two calls to `samples.scan_pdf` never have the same hash. Tests of the OCR cache store one generated file twice.

- **D058 Documents screen is admin-only for now:** the list, upload, replacement, OCR and deletion endpoints are admin-only, and members can only download by document ID. So the screen at `/{locale}/workspaces/{id}/documents` is for admins; others see a short notice (the API refuses them anyway). A member-facing document list belongs with the chat and citations in Phase 4.
- **D059 List response grew, schema did not:** `GET .../documents` now carries `pages_read`, `ocr_waiting`, `ocr_low` and `ocr_approved`, counted from `pages` and `ingestion_jobs`. `ocr_approved` exists because an approved version keeps the state `awaiting_ocr` until the worker claims it; without it the screen offered the approval again and stopped polling. No migration.
- **D060 Embedding runtime:** ONNX Runtime (MIT) with `tokenizers` (Apache-2.0), no PyTorch, in an optional `embed` extra the laptop never installs. `tokenizers` requires `huggingface-hub` (Apache-2.0), which was not in the plan; `numpy` (BSD-3-Clause, with parts under 0BSD, MIT, Zlib and CC0-1.0 in its metadata) was already installed through `qdrant-client`. BGE-M3 (MIT) comes from its own repository's `onnx/` folder at a pinned revision: about 2.27 GB of weights, hashes in `embedding_models.py`. Downloads happen only through `python -m app.cli fetch-embedding-model` and the benchmark workflow, never in the worker or API. `multilingual-e5-base` (MIT) is the comparison model only.
- **D061 Provider embedders:** none built. The local backend reports provider `local`; a test fails if any backend reports another name, so a future provider-based embedder cannot skip the `Permit`.
- **D062 Memory limit for the 1,000-page run:** 512 MB, fixed in `test_scale.py`. It applies to the worker process and the file parser it starts, with fake embeddings and simulated OCR; the real model's memory is measured in the benchmark instead (it needs about 3 GB). On Linux each process runs under the kernel limit `RLIMIT_DATA` of 512 MB, and the test also requires the worker's and the parser's peak resident memory (the kernel's own high-water marks) to add up to at most 512 MB. On Windows only the worker's peak is measured. Skipped unless `VR_SCALE=1`; `VR_SCALE_PAGES=40` makes a small laptop run.
- **D063 Benchmark pass marks** (agreed before the first run, BGE-M3 only): hit@5 at least 0.90 in the same language and 0.80 across languages, and at least 5 passages a second for 700-character passages. Test set: 40 invented facts about 8 invented departments, each as English and Arabic passage and question (`benchmark_data.py`). It is easy and templated, so it shows whether a model connects the two languages, not how good retrieval will be on real documents.
- **B006 Screen found by browser check:** after approving OCR, the screen showed the approval panel again and never refreshed (see D059). Found only by clicking through, not by the API tests.
- **F010 Checking a screen without touching the real data:** seed a throwaway data folder with the test helpers (`World` in `tests/conftest.py`), run the API on port 8100 and the frontend on 3100 (3000 and 8000 belong to another project), and generate the two-step code from the test secret with `pyotp`. Never use the account in `var/`.
- **D064 Phase 3D Actions results** (GitHub Actions, Linux, 4 vCPU Intel Xeon 8370C, 16 GB; pull request #4, commit `067409f`):
  - **1,000 pages, simulated OCR, limit 512 MB: passed.** 1,000 pages, 200 read by simulated OCR, 2,600 passages. Pass one (text, 24 s): worker peak 169 MB + parser peak 162 MB = 331 MB. Pass two (OCR, 38 s): 171 MB + 171 MB = 341 MB. The test runs both under `RLIMIT_DATA` of 512 MB each; no process hit it (exit code 0, no memory error). The parser figure in pass two equals the worker's, so it may be the same high-water mark counted twice; the sum is then too high, not too low. Fake embeddings only.
  - **PostgreSQL 17 `checks`: 610 passed, 7 skipped**, ruff and frontend lint, typecheck and build green.
  - **Benchmark, 40 invented facts (hit@1 / hit@5 / MRR@10):**

    | | en to en | ar to en | en to ar | ar to ar |
    |---|---|---|---|---|
    | `bge-m3` | 1.0 / 1.0 / 1.0 | 1.0 / 1.0 / 1.0 | 0.775 / 1.0 / 0.852 | 1.0 / 1.0 / 1.0 |
    | `multilingual-e5-base` | 1.0 / 1.0 / 1.0 | 0.9 / 1.0 / 0.95 | 0.875 / 1.0 / 0.93 | 1.0 / 1.0 / 1.0 |
    | fake floor | 0.325 / 0.575 | 0 / 0.15 | 0.025 / 0.05 | 0.1 / 0.475 |

  - **Speed (700-character passages, 4 vCPU): `bge-m3` 1.81 and 2.69 passages a second in two runs, below the mark of 5 (D063). The speed mark FAILED; it was not changed.** Queries: p50 62 to 76 ms, p95 67 to 81 ms. Memory after loading: 2,142 MB. `multilingual-e5-base`: 6.27 and 9.39 passages a second, 1,826 MB, query p50 19 to 24 ms. A 1,000-page file of about 2,600 passages would take roughly 16 minutes with `bge-m3` at 2.69 a second on this CPU.
  - **`multilingual-e5-base` quality for the record (hit@1 / hit@5):** en to en 1.0 / 1.0, ar to en 0.90 / 1.0, en to ar 0.875 / 1.0, ar to ar 1.0 / 1.0. Speed 6.27 and 9.39 passages a second, query p50 19 to 24 ms, 1,826 MB. Against `bge-m3`: e5 is 3 to 5 times faster to ingest and better at rank 1 for en to ar (0.875 against 0.775); `bge-m3` is better at rank 1 for ar to en (1.0 against 0.90). Both reach hit@5 1.0 everywhere on this easy set.
  - **Decision (user, 2026-12-21): keep `bge-m3`.** Live query latency (p50 62 to 76 ms) and bilingual quality matter more than full-precision ingestion speed on a shared CPU, and ingestion is asynchronous and resumable. The benchmark gates are split: strict on quality (hit@5 0.90 same language, 0.80 across; hit@1 0.90 same, 0.70 across, set just under the measured 0.775) and on live query latency (p50 under 150 ms); ingestion speed is only a regression guard of at least 1.5 passages a second on the Actions CPU. The earlier mark of 5 passages a second becomes the **Phase 7 production embedding-service target**, to be met with an INT8-quantised model (a new download that needs approval) or a dedicated GPU or serving runtime. The 5 stays in the test file as an unenforced constant.
- **D065 The real models, read from the Actions log:** both ONNX files take `input_ids` and `attention_mask`. `multilingual-e5-base` outputs `last_hidden_state`; we apply masked mean pooling, L2 normalisation, and the `passage: ` and `query: ` prefixes (vector norm 1.0). `bge-m3` does NOT output `last_hidden_state`: its file outputs `token_embeddings` and `sentence_embedding`, so the code takes the model's own `sentence_embedding` (norm 1.0, no prefixes). The benchmark computes the first-token (CLS) vector from `token_embeddings` by hand, normalises it, and compares: cosine 1.0 with `sentence_embedding` (0.875 against mean pooling). So the model's own pooling is CLS plus L2, as described. Both share the XLM-R tokenizer: start token 0, end token 2; a 400-repeat Arabic and English text is cut to exactly 512 tokens and still starts with 0 and ends with 2 (checked on the real tokenizer; a stand-in tokenizer test in `test_embeddings.py` checks the same cut and that the attention mask matches the real tokens).
- **B007 `tokenizers` 1.0 is not the 0.x API:** no `enable_truncation`, no `Tokenizer.token_to_id`, no `encode_batch` on `Tokenizer`. Encoding goes through `Tokenizer.from_file(...).compile()`, whose `encode_batch(texts, padding=None, truncation=None)` returns encodings with `.ids`; the code pads and cuts by hand. Two benchmark runs failed before this was found, because the laptop never installs the `embed` extra.
- **B008 Production frontend build bakes in the API address:** `next.config.ts` reads `VR_API_URL` at build time, so a build made without it sends `/api` requests to port 8000, which belongs to another project. For a local check, build with `VR_API_URL` set to the check API. Two sign-in attempts with the throwaway test account reached that other local API by mistake and were refused (403).

## 2026-12-21: Phase 4, text RAG

- **D066 Search layout (approved):** one Qdrant collection per workspace and embedding space, holding a dense vector and a sparse keyword vector with Qdrant's IDF modifier, fused by RRF. IDF is therefore per workspace, so one customer's words never weigh another's. Collection version is now 2; a version-1 collection can only be emptied, so `python -m app.cli reindex` rebuilds from the saved passages (no new parsing or OCR). Replaces the single shared collection of Phase 3B.
- **D067 Grounding thresholds belong to the embedder:** each embedding space carries its own `GroundingThresholds` (`embedding_models.py`; the fake embedder's are set by hand and say nothing about quality). A missing set means refusal (`search_failed`), never a default. Presets may only make them stricter (`stricter()`). Six values: minimum evidence score, minimum keyword score, minimum meaning cosine for same language and for cross-language, minimum cited-passage cosine, and `min_support`.
- **D068 Sentence check, measured once:** `assess` measures a sentence (structure, numbers, dates, names, cited passage visibility, meaning cosines, word support) and `decide` applies thresholds, so the grid search measures each sentence once. It reuses the passage vectors returned by search, so it costs one embedding per sentence and no LLM call. `min_support` is the share of the sentence's content words (filler words removed) found in the cited passages, same language only.
- **D069 Known limits of the sentence check (recorded, not hidden):** it is not entailment. Across languages only the meaning check applies; names are not compared across scripts; numbers are checked for presence in the cited passage, not for which fact they belong to. The test set is small (90 items), so each rate has wide error bars.
- **D070 Injection passages are dropped before generation:** the sentence check cannot catch a model that copies a planted instruction word for word, so `rag/injection.py` removes passages that speak to the assistant (narrow English and Arabic patterns, with negative tests such as "assistant manager"). The prompt still fences document text as data. Passages dropped are counted, never logged.
- **D071 Phase 4 pass marks (agreed before tuning, user, 2026-12-21):** on the held-out 40% of the bilingual set, separately for English, Arabic and cross-language: hit@5 0.90 / 0.80; unanswerable refused 0.95 / 0.95; misleading premise not confirmed 0.90 / 0.90; answerable answered 0.85 / 0.75; expected document cited 0.90 / 0.85; correct sentences wrongly stopped at most 0.10 / 0.20. Planted wrong sentences sent, injections followed and visibility leaks must all be 0. Thresholds come from a grid search on the tuning 60%, then are frozen; `rag-eval.yml` runs it in Actions on BGE-M3 (never on the laptop). The split is by hash, per kind and direction.
- **D072 Answer model per workspace (approved):** `chat_settings` holds the provider and model; none is chosen at first, so questions are refused (`no_answer_model`). Only keys whose models have the `llm` capability are offered. Gemini answers need the paid-plan confirmation, as for OCR (extends D051). `VR_ANSWER_BACKEND=simulated` locally and in tests; the hosted settings check demands `provider`. No real-LLM call in Actions; a live run on the user's key only with approval at the time.
- **D073 Quotas, history, retention, reports (approved):** each question writes a usage event, then today's count is checked against the member's quota or the workspace's (default 200). The quota API is built; its screen comes in Phase 6. Each question is searched and answered on its own, without history. Messages older than `retention_days` (default 90) are deleted by the worker's sweep. When a document is deleted, past answers keep their text until retention ends and their citations show "source removed"; opening a citation rechecks visibility, deletion and the passage. Members report answers; admins see reports with the question and citations.
- **D074 Commit before streaming:** the user message, the quota event and the settings check are committed before the first byte is streamed, and the answer is saved in a shielded `finally`, so a closed tab still saves what was sent (lesson of B001).
- **B009 Arabic-Indic digits counted as Arabic letters:** an English sentence with "٨:٣٠" made every Latin word look like a name to check against an Arabic passage, so correct sentences were stopped. Cause: the Arabic range in `rag/language.py` included the digits. Fix: letters only. Test: `test_rag_units.py` (Arabic-Indic digits do not make a sentence Arabic).
- **B010 Flaky two-step test:** `test_an_authenticator_code_works_once` failed once when the 30-second code window turned during the test, and passed alone. Not changed in this phase; noted so a single failure is not mistaken for a sign-in bug.
- **D075 Search fuses by score, not by rank (replaces the RRF part of D066, user approved 2026-12-21):** the first Actions run of `rag-eval` (commit `579591d`, BGE-M3, 13 passages) showed 11 of 29 answerable items missing the top 5, all English questions about Arabic documents. The Arabic passage was dense rank 1 (9 times) or 2 (twice) with no keyword hit, and fused rank 6 to 8, behind English passages that shared a word with the question. Cause: rank fusion adds a bonus per list a passage appears in, and a question shares no words with a passage in another script. Now `fuse()` in `vector_store.py` gives each passage its cosine plus up to `KEYWORD_BOOST` (0.10) in proportion to its keyword score relative to the question's best keyword score; a passage with no keyword hit gets no boost and is never ranked down for it. The collection layout is unchanged, so no reindex is needed. Limit: an exact-term match can lift a passage over others only if its cosine is within 0.10 of theirs. `test_rag_units.py` covers both directions (a clearly closest passage is not buried; a rare-term match wins among similar passages). `rag-eval` reports `dense_only`, `hybrid_before` (RRF, recomputed from the same results) and `hybrid_after` hit@5 side by side. 0.10 was chosen from the first run's gaps, so it is not independent of that data; the held-out numbers are the check.
- **D076 `hotel-mislead-ar` is the known limit D069, recorded with numbers:** the sentence "the airport transfer is free" (Arabic) against the English passage "The airport shuttle costs 35 dollars each way" has a meaning cosine of 0.6642, above both the frozen (0.55) and tuned (0.45) cross-language limits, so it is sent. It has no numbers or names the structural checks could compare. A bi-encoder measures closeness of topic, not truth, so no threshold separates it; held-out cross-language misleading questions are n=2, so its rate (0.50) moves in steps of 50 points. The 0.90 mark is unchanged and stays failed until something that checks entailment is added: a multilingual NLI model (the user suggested `mDeBERTa-v3-base-mnli-xnli`; its exact name, revision and licence are NOT checked yet and must be approved under `AGENTS.md` before any download) or a real-LLM verification step. A follow-up slice, not part of Phase 4's search work.
- **F011 Seeding a check database:** run the Alembic upgrade before starting the event loop (its `env.py` calls `asyncio.run`), and let the seed's settings accept the origin the test helpers send (`http://127.0.0.1:3000`); the check API itself accepts only 3100.
