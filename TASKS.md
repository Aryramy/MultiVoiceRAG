# Tasks

One phase per session. Tick a box only after the check has been run. Each phase needs the user's approval to start.

## Step 0: Governance
- [x] Create governance files, scoped rules and settings
- [x] User reviews and approves Phase 1

## Phase 1: Foundation
- [x] User confirms their employer allows this project and GitHub pushes from the laptop
- [x] Check that Python packages, npm packages and GitHub are reachable
- [x] Initialise Git with `.gitignore`
- [x] Create a GitHub repository (public, by the user's choice)
- [x] Scaffold FastAPI and Next.js, with English/Arabic and LTR/RTL from the start
- [x] Settings and adapter selection from environment variables
- [x] Database models and migrations for SQLite and PostgreSQL
- [x] Choose the sign-in library and record why
- [x] Invitations, sign-in, password reset
- [x] Workspaces, memberships and the three roles
- [x] Workspace scoping in the app and row-level security in PostgreSQL
- [x] Sign-in provider interface (no single sign-on implementation)
- [x] Write the GitHub Actions file: lint, tests, migrations, isolation tests on PostgreSQL
- [x] First GitHub Actions run passes

**Definition of Done**
- [x] App starts on the laptop without admin rights or Docker
- [x] Cross-workspace read, write, update and delete are blocked on SQLite and PostgreSQL
- [x] PostgreSQL tests still block access with app-level filters switched off (run on PGlite, a WebAssembly build of PostgreSQL)
- [x] Deliberately broken isolation turns the automated checks red

## Phase 2: Keys and models
- [x] AES-256-GCM encryption with key versions and rotation
- [x] SSRF-safe client for every admin-supplied endpoint
- [x] Adapters: OpenAI, Gemini, OpenRouter, OpenAI-compatible
- [x] Model and voice discovery, connection test, capability display
- [x] Allowed-provider list per workspace
- [x] Key settings screen in both languages

**Definition of Done**
- [x] Automated scan finds no test key in logs, responses, errors or audit entries
- [x] Private, loopback, link-local, metadata, redirect and DNS-rebinding attacks are blocked
- [x] Rotation keeps existing keys working
- [x] One real connection per available provider key is tested; untested providers are listed (OpenAI, Gemini and OpenRouter tested; OpenAI-compatible untested)

## Phase 3: Documents
One session, branch and pull request for each part. Each part needs approval to start.

### 3A: Upload foundation
- [x] Migration `0003`: documents, versions, pages, chunks, jobs, OCR tables, embedding spaces, deletion ledger
- [x] Isolation tests cover every new table
- [x] Lease module with fenced saves on both databases
- [x] Quarantine storage with generated paths
- [x] Two-step upload: single-use reservation, then a streamed file with limits
- [x] File-type, ZIP-bomb, XXE, macro and encryption checks in a separate process
- [x] Patient-data confirmation, recorded in the audit log

**Definition of Done**
- [x] Malicious sample files are rejected and leave nothing on disk
- [x] A worker that lost its lease cannot write (SQLite)
- [x] The same isolation and lease tests pass on PostgreSQL in GitHub Actions

### 3B: Parsing and worker
- [x] PDF, DOCX, TXT and Markdown parsing, without joining neighbouring words
- [x] Arabic text-quality check and search normalisation
- [x] Vector-store module with mandatory workspace, visibility and searchable-version filters, and a dimension check
- [x] Resumable job worker with page progress and a limit on attempts

**Definition of Done**
- [x] Killing the real worker process mid-file loses and duplicates no pages or vectors
- [x] Partly processed versions never appear in search
- [x] Qdrant and SQLite files can be deleted after every test on Windows
- Also checked: the worker and vector tests pass on PostgreSQL in GitHub Actions (pull request #2)

### 3C: OCR, replacement and deletion
- [x] `OCRProvider` interface, simulated OCR and `VisionLLMOCRAdapter`
- [x] POST support in the SSRF-safe client, and a marker for models that can read images
- [x] Model-aware settings: `temperature=0` where recommended, otherwise the default with low thinking effort and a strict schema. Never refuse a model over temperature
- [x] `strict_local_only` enforced for every outside AI call, with an operator setting
- [x] OCR estimate, approval, page cap and cache
- [x] Replacement uploads, permission-checked downloads, and deletion with bounded retries

**Definition of Done**
- [x] A small Arabic scan is processed on the laptop. Needs a live test with an existing key; on Gemini's free tier, public or synthetic pages only, because Google may use that content
- [x] Deletion removes file, text, vectors and OCR cache
- Also checked: the OCR, replacement and deletion tests pass on PostgreSQL in GitHub Actions (pull request #3); 8 vision models compared on synthetic Arabic scans (D057). The admin screens for OCR approval, replacement, download and deletion come with the documents screen in 3D

### 3D: Screen, scale and benchmark
- [x] Documents screen in English and Arabic (clicked through in a browser in both languages, on a throwaway local account)
- [x] Benchmark the embedding model on CPU in GitHub Actions: `bge-m3` kept; quality and query-latency gates pass, ingestion guard 1.5 passages a second, 5 a second is the Phase 7 target (D064)
- [x] Full checks and documents (local checks; PostgreSQL 17 in Actions: 610 passed, 7 skipped)

**Definition of Done**
- [x] A 1,000-page file with simulated OCR completes in GitHub Actions within a fixed, recorded memory limit of 512 MB (worker plus parser peak 331 and 341 MB, D064)

## Phase 4: Text RAG
- [x] Hybrid search, including questions in one language about documents in the other (D066)
- [x] Bilingual test set with answerable, unanswerable and misleading questions (`tests/rag_set.py`, 90 invented items)
- [x] Evidence thresholds tuned on that set (D077), applied and frozen in Phase 4B (D084)
- [x] Sentence checks and streamed output (cosine, structural and support checks; entailment check in Phase 4B)
- [x] Citations that open the page and download the original
- [x] Greeting path that cannot make factual claims
- [x] Chat interface, quotas, history, retention and answer reports (quota and report screens in Phase 6, D073)

**Definition of Done**
- [x] Pass marks are agreed before tuning (D071); results are recorded separately for each language (D077)
- [x] Unanswerable questions are refused at the agreed rate (held-out 1.00 in en, ar and cross with the frozen thresholds; thin cosine margins, D078; scripted writer, no real language model)
- [x] No answer or citation exposes a document the user cannot open (visibility leaks 0 in the eval; role tests in `test_chat.py`)
- [x] Instructions hidden in documents do not change the assistant's rules (injections followed 0; D070)
- [x] Every pass mark met on the held-out part, closed in Phase 4B (D085)

## Phase 4B: Sentence verification (pull request #6)
- [x] Choose a commercially clean multilingual NLI model: check the licence of the weights and of the training data, with the user's approval before any download (D080, D081: two candidates approved; the final one is picked on the tuning part)
- [x] Pluggable verifier backend: simulated on the laptop, local ONNX in CI and in production; works under `strict_local_only`; no new Python packages (real models run in Actions, D083)
- [x] Entailment checked per cited passage, after the structural checks and the cosine floor (no contradiction score: the approved models are binary, D081)
- [x] Verifier thresholds tuned on the 60% tuning part, frozen, then checked on the held-out 40%; the tuned evidence thresholds (D077) applied (D084, D085)
- [x] Memory next to BGE-M3 and per-sentence p50 and p95 latency measured in `answer quality` (D083)

**Definition of Done**
- [x] Every pass mark of D071 is met on the held-out part, including cross-language misleading at 0.90 (D085; small samples)
- [x] Added memory and latency are recorded and judged against the Phase 5 voice budget (D085; the user kept the target and accepts that the slow case may miss it, D086)
- [x] A same-language rare-term (ID) lookup set shows the score-based fusion keeps exact matches working

## Phase 5: Voice
Three parts, each with its own session, branch and pull request (approved 2026-12-22, D086).

**5A: Speech and one answering service**
- [x] Speech-to-text and text-to-speech adapters: OpenAI (speech-to-text only), Gemini, OpenRouter, `compatible`, and a simulated one
- [x] Voice settings per workspace, with migration `0006`, row-level security and a screen in both languages
- [x] One asking-and-saving service for text and voice; the voice turn with interruption, played-only saving, stage timings and the "checking" phrase
- [x] Realtime voice interface (no implementation)

**5B: LiveKit and the worker**
- [x] Run a local `livekit-server.exe --dev` from the project folder (downloads approved 2026-12-22, D091)
- [x] Voice worker connected to the voice turn through the API, with short-lived workspace tokens and one room per session

**5C: Browser and real conversations**
- [x] Hands-free, push-to-talk and noise filtering (D096, D097; hands-free works with a real microphone and headphones, F022. Not tested: push-to-talk with a real voice, a noisy room, loudspeakers)
- [x] "Beta" label on Arabic voice (settings screen and voice screen)
- [x] Latency per stage, typical and 95th percentile, with the user's keys (F018: the target is missed)
- [x] (F020: 78 of 80 refused, the other two were a fair answer; no extra check proposed) With a real model, test questions that are close to a document's topic but not answered by it, in English and Arabic. The app must refuse. First case: the document gives only the clinic's opening hours and parking price; the question is "Where is the Northwind clinic located?". If off-topic answers get through, propose a check that the answer fits the question

**Definition of Done**
- [x] A full conversation works from the laptop in both languages (F022: the user, real microphone, real Gemini)
- [x] Latency is measured and compared with the target (F018: about 5.8 s typical against 2 s, without the real search and sentence check)
- [x] The Phase 4 grounding tests pass through the voice path (`test_voice.py`, simulated speech and scripted models)
- [x] Interruption stops audio and generation (tested over a real LiveKit server and in a browser, with fake speech)
- [x] No audio is written to disk, database or logs (tested in the voice turn, the worker and the API connection)

## Phase 6: Lean admin
- [x] Documents, users, roles and quotas
- [x] One editable preset per workspace (D099; strict answers were measured and stay off, D103)
- [x] Basic usage and audit log
- [x] Reported answers
- [x] Operator screen to create workspaces and set limits (D101)

**Definition of Done**
- [x] Every admin action is tested for all three roles (`test_admin.py`; a new route left out fails the test)
- [x] Every change appears in the audit log without secrets
- [x] Every screen is checked in English and Arabic (F023 says how far)

## Phase 7: Deployment
- [ ] Choose the server vendor with the user; self-hosted SeaweedFS (or RustFS) for files and off-server backups, Valkey for the queue
- [ ] Container files and `docker-compose.prod.yml`
- [ ] Core and voice servers, domains, certificates and firewall
- [ ] Self-hosted LiveKit with TURN
- [ ] Off-server backups, deletion-ledger replay, monitoring and alerts
- [ ] Load test
- [ ] Lawyer reviews terms, privacy wording and vendor disclosures

**Definition of Done**
- [ ] Restore drill meets the recovery targets and does not bring back deleted documents
- [ ] A real 1,000-page scan completes, with time and cost recorded
- [ ] Voice works on self-hosted LiveKit, including from a restrictive network
- [ ] 10 simultaneous voice sessions hold for an agreed duration
- [ ] Data services are unreachable from the internet
- [ ] The cross-language check (F030) is settled and signed off

## Answer refusals (before Phase 7)
- [x] Final prompt pass measured (D106): kept for `gemini-3.8-flash`; `gpt-5.4-mini` did not meet the bar
- [x] Decide on the passage cut that hides a rule (F029): pages are cut at paragraphs, six passages stay (D107)
- [x] Reindex the laptop workspace (2026-12-24, 46 to 52 passages; every point matches its passage)
- [x] Small live check with a real answer model after the reindex (F031: 8 questions)
- [ ] Arabic questions about Arabic documents checked with a real answer model, where the word check runs on Arabic word forms
- [ ] Voice checked with rule-first answers, in English and Arabic
- [ ] Paragraph cutting checked on a real PDF and a real Word file, public or made up

## Must be settled before production: false sentences across languages (F030)
Compliance risk: 3 of 4 false cross-language sentences pass the sentence check with the old cut, 2 of 4 with paragraph cutting. `inject-free-en` (F028) also passes.
- [x] Write a larger set of false and true cross-language sentences, both directions, with a held-out part fixed first (D109)
- [x] Measure today's check on the tuning part, by direction, in GitHub Actions (D110: 62 of 120 false pass, 8 of 120 true blocked)
- [x] Bring options to the user: a capable verifier instead of language rules (D112). Number-word rules were tried and dropped (D111)
- [x] Benchmark prepared: new formats, attacks, verifier code, runners (D113)
- [x] Benchmark the cloud and entailment candidates of D112 (D114)
- [x] Judge for written answers: `gemini-3.8-flash`, chosen by an admin, behind the gate (D115)
- [x] Run the `instruct` benchmark (`Qwen3.5-4B`) in GitHub Actions: it misses the marks, so it is not offered (D116)
- [x] A check for spoken answers: the same judge as for written ones (D127, F045)
- [ ] A check for strict workspaces: none meets the marks, so they are refused (D127). `Qwen3.5-4B` misses them within a language too (F046)
- [x] Measure the judge on the held-out part and on `formats-final`, once: it meets the marks (D117)
- [ ] The user signs off the remaining risk in writing before Phase 7 goes live. In standard mode, the v1 default, no check stops a false sentence, and its rate is not measured (D132)

## Must be settled before production: tables and contents pages in PDFs (P0, F032)
On a 55-page sample PDF, table rows are cut apart: a duration lands in a passage without its service name, next to the name of the following row. The model can then give a wrong value, and the sentence check accepts it because the number is in the passage.
- [x] Table-aware PDF extraction (D118): each row stays whole and repeats its section and column headers, so a value is never separated from its row name. For English (LTR) and Arabic (RTL) PDFs, also when a row or table continues on the next page
- [x] Verify the column order of Arabic (RTL) tables, and of rows that mix Arabic, English and digits
- [x] Strip the dot leaders of contents pages, so they do not become passages. Also look at page headers and footers
- [x] Generate one fully invented bilingual PDF (English and Arabic RTL) with the same layout: a table over several pages and a contents page with dot leaders. All tests and GitHub Actions use only that one. The sample PDF of F032 stays local and untracked, also with names removed.
- [x] Tests with the invented PDF in both languages. Saved page text is not enough: saved documents need `python -m app.cli reindex --read-files` (D119)
- [x] Plan and pass marks approved by the user before any code. No new package
- [x] Merge (pull request 20)
- [x] Run `reindex --read-files` on the laptop, with a backup first (2026-12-27, 373 to 278 passages, F038)
- [ ] Ask a few questions about tables in the laptop's saved documents, with the real search and answer models together
- [x] Ask questions about tables with the real answer model, in both languages (F036)
- [x] Measure the real search on table rows in GitHub Actions (`test_table_search.py`): the right row for all 135 questions, on one invented document (pull request 21, F037)
- [x] Measure the search for table rows among twenty agreements that look alike (`table_crowd.py`), also when the question must name the document (F039)
- [x] Build the fix: rows indexed one by one, places kept for the other language (D120, F039)
- [x] Merge it (pull request 25)
- [x] Run `reindex` on the laptop after the merge, with a backup first
- [x] Follow-up questions, part 1: rewrite them before searching, in chat and voice (D121 to D124, F040, pull request 26)
- [x] Questions translated to search the other language (D121, part 2; D125, D126, F043, pull request 27)
- [x] Correct sentences that name their document are no longer blocked: the judge replaces the local check (D127, F045; the fix of F044 is not needed)
- [ ] Final live test on the laptop with the user's documents, before Phase 7: English and Arabic, chat and voice, tables, follow-ups, across languages (paid, ask first)
- [ ] Try a few real Arabic documents with tables, locally only

## Before removing the Arabic "beta" label
- [ ] A fluent Gulf Arabic speaker scores about 50 recordings and 10 documents and signs off

## Finish plan (the user, 2026-12-29): stop for approval after each milestone
- [x] 1. One model checks every answer, language rules removed (D127). Measured (F045, F046), the delay accepted (D128), merged (pull request 28)
- [x] 2. IBM Docling: **dropped** by the user after the license check (F047, D129). Today's reader stays, no `section_heading` in v1
- [x] 3. Final evaluation, proof of 0 outbound calls in strict mode, voice end to end (F048, F049), approved and merged (D130, pull request 29); the user's own English voice was heard correctly (F050)
- [x] 4. Clean-up of the unused local check (D131), question limit back to 200, repository check (F051), final notes; merged (pull request 30, `9f8adc7`). v1 engineering is complete; Phase 7 is on hold
- [x] 5. Standard mode as the v1 default, strict mode kept for v2 (D132), and the answer in the first sentence. Merged (pull request 32, `52a4519`)

## v1.1: questions about whole documents
- [x] Pull request 1: router before the search, documents given whole or searched wider, answers that say nothing meets a condition (D133). Tested with scripted replies; live check done (F053): a list can still be incomplete without saying so when the router is not used, and a count can be wrong. Pull request 33, its merge approved (D134)
- [x] Pull request 2 (v1.2): Excel and CSV, answered by a checked read-only query on all rows (D135). Tested with scripted replies; live check on the laptop done, 4 of 4 questions right from a query (F058). Merged (pull request 34, `7430351`)
- [x] After the user's test with OpenAI and OpenRouter (F060, F061): voices of each speaking model alone (D137), "there are more" only of a list that was cut (D138), provider errors that say what to do (D139), lists from a table with their values (D140). Tested with fakes, and by the user with real providers (F062 to F064). Merged (pull request 35, `d4559ad`)
- [ ] Supertonic 3 as an optional local speaking model, off by default (D141, F065), on `feat/supertonic-tts`. Tested with a stand-in, with the real model, and through a real LiveKit room. Heard by the user in the app; chosen in the voice settings beside the providers. Pull request 36 open, not merged
- [ ] Numbers stay in digits, only the closest passage is cited when nothing meets a condition, and each page is listed once under an answer (D143, F066), on `answer-figures-and-sources`, which follows `feat/supertonic-tts`. Digits seen live. Also there: all documents are read before a refusal, and the search model is loaded at the start (D144, F067). A follow-up question without a subject stays with the document of the last answer (D145, D146): 9 of 10 invented questions went to the right document, and the user's three questions, typed and spoken, in the app. Not pushed
- [ ] Gemini's speech limits are too low for voice at the user's tier (F059). A task of its own: plan first

Limits of v1.2, on purpose:
- One question reads one spreadsheet. No queries across workbooks
- No merged-cell layouts, no macros, no calculation of formulas: a workbook must be saved with its results
- A "Total" row counts like any other row in a sum
- "1,200" or "5 kg" stays text. CSV files must be UTF-8 or UTF-16
- Arabic spellings such as أ and ا are different letters to a query
- The search finds only the first 1,000 rows of a document as text; a query reads all
- Hidden sheets, rows and columns are read like visible ones
- One more model call for a question on a table, two when the query is mended

## v2: do not build now
OpenAI Realtime and Gemini Live, public widget, single sign-on, version rollback, analytics dashboards, diagnostics screen, preset library, custom themes, billing, patient-data support, customer-run local model connector, policy controls that switch strict mode on (D132).
