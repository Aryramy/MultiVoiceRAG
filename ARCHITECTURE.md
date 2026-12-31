# Architecture

The v1 design as approved on 2026-12-20, amended on 2026-12-21 by the open-source rule (D036 to D040), on 2026-12-22 for voice (D086), on 2026-12-23 for password-only sign-in (D105), on 2026-12-24 for the judge of written answers (D115) and on 2026-12-29 for the judge of every answer (D127) and for standard mode, in which v1 sends answers without that judge (D132). Changing a locked decision needs the user's approval and an entry in `MEMORY.md`.

## 1. Locked decisions

| Area | v1 decision | Accepted trade-off |
|---|---|---|
| Open source only | Every part of the platform is OSI-approved open source, preferring permissive licenses. The only outside APIs are OpenAI, Google Gemini and OpenRouter, behind the provider adapters. Rules in `AGENTS.md` | Some managed conveniences are not available; we run more ourselves |
| Hosting | Own servers in Europe, Docker Compose | We own patching, monitoring and recovery |
| Files and backups | Self-hosted S3-compatible storage behind a generic S3 interface: SeaweedFS (Apache-2.0) first, RustFS (Apache-2.0) supported. Backups go to a different server from the one they protect | We run and patch the storage too |
| Tenancy | Operator creates each workspace and invoices manually | No self-serve sign-up |
| Keys | Workspace admin supplies LLM, speech-to-text, text-to-speech and OCR access; no platform fallback | Nothing works until a key is added; voice may need a second provider |
| Platform-paid | Embeddings, servers, storage | Needs hard caps per workspace |
| Local models | Only when a deployment flag marks the instance local or self-hosted | Hosted customers cannot use laptop models |
| Users | Invited and signed in, with per-user quotas | No public widget |
| Sign-in | Established library, email invitation, then email and password for everyone | No single sign-on; a stolen password is enough to sign in, admins and operators included |
| Sensitive data | Identifiable patient records prohibited by terms and confirmed at upload | No automatic detection |
| Documents | PDF, DOCX, XLSX, CSV, TXT, Markdown; up to 1,000 pages or 200 MB | Other formats wait, `.xls` and `.xlsm` among them |
| OCR | The workspace's own vision-capable provider, behind a replaceable interface; estimate and approval first; monthly page cap; cached within a workspace | Provider sees scanned pages and must be disclosed; a model can return plausible but wrong text without a confidence score |
| Local only | `workspaces.strict_local_only` blocks every outside AI call: LLM, speech, embeddings and OCR | No cloud models for that workspace |
| Embeddings | One self-hosted multilingual model for every workspace | Slow bulk indexing without a GPU |
| Voice | Cascaded, over self-hosted LiveKit; hands-free, push-to-talk, interruption | No realtime speech-to-speech |
| Arabic voice | Beta. Understands MSA, targets Gulf, replies in MSA | No Gulf support promise until a fluent speaker signs off |
| Grounding | Refuse on weak evidence; answer from the passages found, with citations. `VR_VERIFICATION_MODE` is `standard` in v1: no second model checks the sentences. `strict`, with the check, is built and waits for v2 policy controls (D132) | A wrong or unsupported sentence can be sent; members must open the source |
| Retention | No audio stored; transcripts 90 days, adjustable by admin | No audio for diagnosis |
| Scale | 10 workspaces, 200 users, 10 simultaneous voice sessions, 100,000 pages | No automatic failover |

## 2. Topology

```mermaid
flowchart LR
  U[Browser] -->|HTTPS| P[Reverse proxy]
  U <-->|Audio| LK[LiveKit and TURN]
  subgraph Core[Core server]
    P --> W[Next.js]
    P --> A[FastAPI]
    A --> PG[(PostgreSQL)]
    A --> Q[(Qdrant)]
    A --> R[(Valkey)]
    R --> IW[Ingestion worker]
    IW --> PG
    IW --> Q
    A --> E[Embedding service]
    IW --> E
  end
  subgraph Voice[Voice server]
    LK <--> VW[Voice workers]
  end
  VW -->|Authenticated API| P
  A --> S3[(SeaweedFS, S3 interface)]
  IW --> S3
  IW --> OCR[Customer's vision provider for OCR]
  A --> LLM[Customer's LLM provider]
  A --> SP[Customer's speech providers]
```

- PostgreSQL, Qdrant, Valkey and SeaweedFS are never exposed to the internet.
- Voice workers use the authenticated API and hold no database credentials and no customer keys. Audio goes through the API, which calls the speech providers: one more network step, so keys stay in one place.
- If the voice server fails, text chat keeps working.
- **Voice session:** the member's start makes a row and a room of its own. A worker takes waiting sessions with the worker secret, and gets a token for that one session: 5 minutes, renewed while the member still belongs to the workspace, 30 minutes at most. Room tokens open one room and last 2 minutes, to join. The LiveKit secret stays in the API.
- **Worker connection:** one WebSocket per session, described in `app/voice/protocol.py`. Browsers are refused there. Each question looks up the member's role again. A lost connection counts as an interruption and ends the session.
- **Browser:** only `frontend/lib/voice-client.ts` uses LiveKit. The browser decides when speech starts and ends: by the talk button, or by loudness in hands-free mode. While the talk button is up, only silence is sent.

### LiveKit ports on the voice server

| Purpose | Port |
|---|---|
| HTTPS signalling and TURN/TLS | 443 TCP |
| Certificate issuance | 80 TCP |
| WebRTC over TCP | 7881 TCP |
| TURN/UDP | 3478 UDP |
| WebRTC media | 50000-60000 UDP |

LiveKit and TURN each need their own domain name and a trusted certificate.

## 3. Laptop and cloud adapters

| Part | Laptop | Cloud |
|---|---|---|
| Runtime | Python 3.12 in `.venv`, local `node_modules` | Containers |
| Database | SQLite file | PostgreSQL with row-level security |
| Vectors | Embedded Qdrant, small sets only | Qdrant server |
| Jobs | In-process worker, jobs in the database | Valkey queue, same job records |
| Files | `var/` folder | SeaweedFS (or RustFS) through the S3 interface |
| Embeddings | Fake by default, real model on request | Embedding service |
| Voice | Local `livekit-server.exe --dev` (Apache-2.0, no Docker or admin rights), from Phase 5 | Self-hosted LiveKit |

Embedded Qdrant allows one process at a time, so the local API and worker share a process. The job table is the source of truth in both environments; Valkey only delivers work.

## 4. Multi-tenant schema

Every table marked T has `workspace_id`, app-level scoping and forced row-level security. All of it is built. Rows below a document also carry the workspace in their foreign key, so they cannot point at another workspace's parent.

```mermaid
erDiagram
  WORKSPACE ||--o{ MEMBERSHIP : has
  USER ||--o{ MEMBERSHIP : holds
  WORKSPACE ||--|| PRESET : uses
  WORKSPACE ||--o{ PROVIDER_KEY : owns
  WORKSPACE ||--o{ DOCUMENT : owns
  DOCUMENT ||--o{ DOCUMENT_VERSION : has
  DOCUMENT_VERSION ||--o{ PAGE : contains
  DOCUMENT_VERSION ||--o{ CHUNK : contains
  DOCUMENT_VERSION ||--o| INGESTION_JOB : processed_by
  EMBEDDING_SPACE ||--o{ DOCUMENT_VERSION : indexes
  WORKSPACE ||--o{ CONVERSATION : owns
  CONVERSATION ||--o{ MESSAGE : contains
  MESSAGE ||--o{ CITATION : has
  CHUNK ||--o{ CITATION : supports
```

| Table | T | Key fields |
|---|---|---|
| `users` | | email, password hash, operator flag |
| `access_tokens`, `sign_in_attempts` | | hashes only; sessions, attempt limits |
| `workspaces` | Own policy | name, allowed providers (empty means all), `strict_local_only`, limits on OCR pages per month, document pages and members; changed by the operator only |
| `memberships` | T | user, role (`admin`, `staff`, `client`), daily question quota (empty means the workspace's) |
| `invitations` | T | email, role, token hash, expiry |
| `presets` | T | assistant name, welcome, disclaimer and starter questions in English and Arabic; strict answers on or off. Shown only, never sent to a model |
| `provider_keys` | T | provider, endpoint, encrypted key (nonce included), key version, last 4 characters, models, voices, last test; one per provider |
| `documents` | T | title, visibility, deleted time |
| `document_versions` | T | upload reservation and expiry, file hash, storage key, state, pages, language, embedding space, and of a spreadsheet its sheets with columns, types, number of rows and three sample rows (`tables`); at most one `searchable` per document |
| `pages` | T | original text, source (`text`, `ocr` or `skipped`), quality, content hash, OCR result (`high`, `medium`, `low`, `unreadable` or `declined`) |
| `chunks` | T | original text, normalised text, page range, vector ID |
| `ingestion_jobs` | T | state, next page, attempts, lease token and expiry, OCR pages reserved, OCR month and approval time, attempts at approval, error code |
| `embedding_spaces` | | provider, model, dimension, collection version; add-only, so vector spaces cannot be mixed unnoticed |
| `ocr_cache` | T | file hash, page, provider, model version, prompt version, result |
| `ocr_usage`, `ocr_settings` | T | pages reserved and used per month; provider, model, Gemini paid tier confirmed |
| `chat_settings`, `voice_settings` | T | answer model, model that checks every answer, retention, quota (200 questions a day for each member unless changed); speech-to-text model, text-to-speech model and voice; Gemini paid tier confirmed |
| `voice_sessions` | T | member, conversation, language, hash of the worker's token, expiry; the row exists only while the session is open |
| `conversations`, `messages`, `citations` | T | user, text, language, refusal reason, source (`text` or `voice`), interrupted, the complete question a follow-up was answered as |
| `answer_reports` | T | message, reporter, reason, reviewed when and by whom |
| `usage_events` | T | user, kind, quantity, latency, provider |
| `audit_logs` | T | actor, action, target, time; never secrets |
| `deletion_ledger` | T | target (one entry each), requested, attempts, last error, next retry, completed; no delete right and the target cannot be changed; copied outside backups |

### Isolation

- Each PostgreSQL transaction sets the workspace with `SET LOCAL`. With no workspace set, queries return no rows.
- The app role does not own the tables and has no `BYPASSRLS`. Tables use `FORCE ROW LEVEL SECURITY`.
- A user's own membership list and operator workspace creation use narrow, separately tested paths.
- `audit_logs` is append-only for the app role.
- Migrations run as a separate owner account. They stop if the app role is a superuser or has `BYPASSRLS`.
- The vector module requires workspace and role on every call. A missing value raises an error.

### Access

| Action | Admin | Staff | Client |
|---|---|---|---|
| Search and download `public` | Yes | Yes | Yes |
| Search and download `internal` | Yes | Yes | No |
| Search and download `admin_only` | Yes | No | No |
| Manage documents, users, keys | Yes | No | No |
| See usage, reports and the audit log; edit the assistant | Yes | No | No |
| Set a workspace's allowed providers, `strict_local_only` and limits | Operator only | No | No |
| See own conversations | Yes | Yes | Yes |
| See others' conversations | Reported answers only | No | No |

`public` means everyone in the workspace, not the internet. The operator has no in-app access to customer content. Old citations are checked against current permissions when opened.

### Sign-in

- fastapi-users handles password hashing, password checks, reset links and session storage.
- The browser cookie is HTTP-only. The database holds only a hash of it.
- Membership is checked on every request, so removal and role changes apply at once.
- Open invitations count towards the member limit, and it is checked again when one is accepted. Lowering a limit removes nothing. On PostgreSQL, additions to one workspace take turns, so two at once cannot both take the last place.
- One-time links carry their token after `#`, so it never reaches server logs.

## 5. Ingestion

```mermaid
flowchart TD
  U[Admin uploads file] --> C[Patient-data confirmation]
  C --> S[Stream to quarantine, hash and check limits]
  S --> V{File checks pass?}
  V -->|No| X[Reject with clear reason]
  V -->|Yes| B[Take next page batch]
  B --> T{Text present and readable?}
  T -->|Yes| K[Chunk original and normalised text]
  T -->|No| N{OCR approved and within allowance?}
  N -->|No| W[Pause for admin]
  N -->|Yes| O[OCR or cached result]
  O --> K
  K --> E[Embed and write vectors]
  E --> P[Save progress]
  P --> M{More pages?}
  M -->|Yes| B
  M -->|No| R[Make new version searchable and remove the old one]
```

- **Upload:** two steps. The first records the name, visibility and patient-data confirmation, and returns a reservation that expires and works once, for that admin only. The second streams the file to quarantine, counting bytes as they arrive.
- **File checks** run in a separate process with no app secrets, a time limit and a memory limit. Linux enforces memory exactly; Windows watches it, so a sudden spike can pass briefly.
- **Leases:** every batch save first updates the job row, and only if the worker still holds an unexpired lease by the database's clock. The row stays locked until pages and progress commit together.
- **Vectors:** a lease cannot protect Qdrant. Points carry the workspace, document, version, visibility and attempt number. Retries delete by version and page range, for their own and earlier attempts only. Search accepts only points that match a committed chunk of a `searchable` version.
- **Embedded Qdrant:** one client per process, owned by the API and shared with its worker. Kill tests start, kill and restart one process at a time.
- Progress is saved after every batch. Writes are repeatable, so a restarted worker resumes safely.
- **Pages:** PDF pages are real. DOCX, TXT and Markdown text is cut into pages of about 4,000 characters at line or word breaks, larger where needed to stay within 1,000.
- **Tables:** in PDF and Word files each row becomes one line, `| Header: value |`, under its section title. Found by layout alone: drawn lines, background colours, columns that line up. Contents lines and repeated headers and footers of a PDF are left out. Arabic letters are put in order by their position on the page. A page that cannot be laid out keeps its plain text (D118).
- **Excel and CSV (D135):** `app/ingestion/tabular.py` reads the whole file once, in the sandbox, and writes a SQLite file of its own for this version: `<data folder>/documents/tables/<workspace>/doc_<version>.sqlite`, one table for each sheet, never in the app's database. It is deleted with the version. The first of the first ten rows with two filled cells names the columns. A column holds numbers when more than half of its filled cells are plain numbers; its other cells go to a column beside it, `Price (text)`. A column with a number such as `007` stays text. The first 1,000 rows of a document, shared by its sheets, also become text for the search, `| Header: value |` like other tables. A workbook with macros, or with formulas whose results were never saved, is refused.
- **Passages:** whole paragraphs of a page, up to 700 characters; a heading stays with its text. Longer paragraphs are cut at line breaks, then sentence ends, then anywhere. Wrapped lines (PDF) are joined first (D107). `python -m app.cli reindex`, with the API stopped, brings saved documents up to date with a new way of cutting or a new embedding model (D108). With `--read-files` it reads the stored PDF and Word files again first (D119). A table row is never cut; one too long for a passage is written on several lines that repeat the cells naming it.
- **Search index:** a passage has one point of its own, and one for each table row in it, all naming the passage. Row points, and the keywords of every point, are read below the document's title (D120). Collection version 3; `python -m app.cli reindex` moves saved documents from older ones. Until then those documents are not found.
- **Quality:** judged on the raw text before any normalising. Unusable pages are kept without passages; if any remain at the end, the job pauses and the version waits for OCR, unsearchable.
- **Attempts:** each claim counts, crashes included. Past the limit the job fails with `too_many_attempts`.
- The old version stays searchable until the replacement is complete. v1 offers no rollback.
- **Vision OCR:** one page at a time, drawn in the sandbox as a greyscale PNG at up to 200 DPI and 2,000 pixels. No tools, fixed output schema (`text`, `confidence`), page images treated as untrusted. Temperature depends on the model: 0 where the provider recommends it; otherwise the default, with low thinking effort and the strict schema. A model that refuses a setting is retried with the next simpler one, which is then remembered. No model is refused for rejecting `temperature=0`.
- **OCR approval:** the admin sees the pages waiting, how many are cached and this month's allowance, and approves that exact count. Approval reserves the pages in one conditional update, so two approvals cannot both fit. Each page read moves one page from reserved to used; a pause, failure or deletion returns the rest. Resuming reads only the waiting `skipped` pages and never parses the file again. Files that are not PDFs cannot be drawn: the admin publishes them without those pages.
- **OCR cache:** by workspace, file hash, page, provider, model and prompt version. A cached page costs nothing. It is never shared between workspaces.
- **OCR results:** `low` pages are indexed and listed for the admin. `unreadable` pages, and text that fails the quality check, stay unindexed. A schema failure after the retries is kept as `unreadable`.
- **Gemini free tier:** Google may use free-tier content to improve its products. Use it only with public or synthetic pages, never workspace data. Choosing Gemini for OCR needs the admin to confirm a paid tier, and that is audited.
- **Replacement:** one replacement at a time per document; the title stays. When it becomes searchable, the old version goes to the deletion ledger.
- **Downloads:** by role and visibility, as search. Only admins may name an older version. Sent as an attachment, with `nosniff`, a sandbox policy and no caching.
- **Deletion:** search access and downloads end at once. The deletion ledger then removes vectors, passages, pages, the OCR cache (unless another version of the workspace has the same file), the file and the rows. It waits while the job holds a live lease, and the worker checks for deletion before each batch or page. Failures retry 8 times over about 4 hours, then show as stuck to the admin. Backups go within 30 days. `python -m app.cli replay-deletions` repeats every entry after a restore.

## 6. Answering (text and voice)

```mermaid
sequenceDiagram
  participant U as User
  participant V as Voice worker
  participant A as API
  participant S as Search
  participant L as LLM
  U->>V: Speech (voice only)
  V->>A: Audio of the question
  A->>A: Transcript from the customer's speech provider
  Note over U,A: Text chat sends directly to the API
  A->>L: Question, earlier questions, titles the member may open
  L-->>A: Complete question, its documents, search or read whole
  A->>S: Query, workspace, role
  S-->>A: Passages and scores
  alt Evidence is weak
    A-->>U: Refusal in the user's language
  else Evidence is strong
    A->>L: Question and passages
    loop Each sentence
      L-->>A: Sentence with citations
      opt Strict mode only
        A->>A: Check citations, then the judge model checks the meaning
      end
      alt Standard mode, or passes
        A-->>V: Sentence and its audio, without citation marks
        V-->>U: Speech
      else Fails
        A-->>U: Stop and say the rest could not be confirmed
      end
    end
  end
```

- Search combines dense and keyword results. A passage counts as its best table row, and question words are no keywords. Evidence thresholds are tuned on a bilingual test set, not guessed.
- Of the six passages a model may get, two places are kept for documents in the other language, when they hold evidence. Every query, this one too, filters by workspace, version and visibility (D120).
- `VR_VERIFICATION_MODE` is set for the whole instance and counts for text and voice alike (D132):
  - **`standard`, the v1 default:** each sentence is sent as the answer model writes it, with its citations. A citation of a passage that was not given is taken out. Nothing checks that a passage supports its sentence, or that every sentence has a citation. If the model fails halfway, the answer says it was cut off.
  - **`strict`, for v2 policy controls:** the judge below checks every sentence, and the first that fails stops the answer.
- The provider gate, rights, evidence check, removal of planted instructions and quotas are the same in both modes. A `strict_local_only` workspace still sends nothing outside: in standard mode it can be answered by a model on its own server, in strict mode it is refused.
- The first sentence answers the question, then come its conditions and limits (prompt `answer-9`).
- In strict mode every answer, written or spoken, is checked by the measured language model an admin chose as the judge (D127). Without one, questions are refused before any model is asked. No local model has met the marks, so `strict_local_only` workspaces are refused too.
- The judge gets a written answer whole, up to eight sentences with the passages they cite, in one call. Of a spoken answer it gets the first sentence alone, then up to four at a time. It must quote its proof, which code then looks up. It goes through the provider gate. If it fails, the answer stops; nothing takes its place.
- Strict answers raise the evidence thresholds, for text and voice. They can never lower one. Without measured values for the active models, strict cannot be switched on, and a workspace that already has it is refused an answer.
- Greetings skip search and cannot make factual claims.
- Before every search that follows a question, not a greeting, the workspace's answer model says in one short call what it asks for (`app/rag/router.py`, D133): the question made complete, its translation when the member may open documents in the other language, the documents it is about, and whether it needs all of them. It is given the member's last three questions, the titles of the documents their answers cited, and title, kind and pages of up to 100 documents the member may open now, and of a spreadsheet the names of its sheets and columns. Never other document text and never an earlier answer.
- Its reply is checked: a completed question may bring no number, date or name of its own, except from the title of a document it chose, and the documents are looked up again with the member's rights. No usable reply, or more than `VR_REWRITE_SECONDS`: the question is searched as asked. The chat shows "Understood as".
- **A particular fact:** the search above, first in the documents the question is about, then in all when those hold no evidence.
- **A list, filter, comparison, count or summary:** the documents are given whole, up to `VR_FULL_DOC_CHARS` together, without the evidence check: how close a passage is says nothing about a question on all of them. Longer ones: up to 18 passages of them that pass the evidence check.
- **The rows of one spreadsheet (D135):** the answer model writes one `SELECT` (`app/rag/table_sql.py`), in a call of its own through the provider gate, from the column names and types and three sample rows. `sqlglot` lets one `SELECT` on the tables of this document through, and what runs is written anew from what it understood. `app/adapters/table_store.py`, the only module that opens these files, then runs it read-only, with an allowlist for tables and functions, 2 s and 100 rows; the member's rights are looked up again before and after. A query SQLite cannot understand may be mended once. The answer model gets the rows and their number, counted by code, and cites the document and sheet. Code also tells it whether the list was cut or is complete, and only of a cut one may it say that there are more (D138). Without a result, or with more than one spreadsheet to choose from, the document is read as in the line above.
- **When the choice of documents is wrong (D144 to D146):** the router chooses from titles and column names, so code does not rely on it alone. For a question that needs a whole document or a query, the documents cited by the last answer are read when the router names none, unless a word of the question stands in the title or a sheet name of another document, or all documents are meant. They are also read first when the last answer came from documents that are not spreadsheets and the router names only spreadsheets that the question does not speak of; those come next. When the answer model finds nothing in the documents chosen, all documents the member may open are read once before the refusal. That costs at most two more answer calls, and none when there is nothing new to read. The search model is loaded beside the start of the API, so the first question does not wait for it.
- Only when the code finds a document complete, with no unread page, no row that is missing in its text and no passage left out, may the model say that nothing in it meets the condition. A written answer from a complete document may then have 20 sentences in standard mode, otherwise 8.
- A translation only searches the documents in its language. What it finds passes the same evidence check and takes at least two of the places (D121, D125). A wrong-looking translation: searched without it.
- Interruption cancels speech, generation and queued sentences. The transcript records only the sentences played in full, and marks the answer as interrupted.
- Silence and noise ask nothing: quiet audio is never sent to a provider, and a transcript without words is dropped.
- If no sentence is ready about 1.5 s after the question, a fixed phrase says the documents are being checked. It is timed on its own and never counts as first audio.
- **Speech on the own computer (D141):** `VR_TTS_PROVIDER=supertonic` adds one model on the CPU of the API (`app/voice/local_speech.py`). The voice settings then offer it as "Built-in voice" beside the providers, and it speaks for each workspace that has no speaking provider saved. The default, `workspace`, is the provider path above, and then nothing of it is loaded. It makes no outside call and never downloads its model. Sentences are cleaned of markup, figures become words, and long ones are spoken in parts (`app/voice/spoken_text.py`); the text on the screen and in the database stays as it is. Its 44.1 kHz are converted to the 24 kHz used everywhere else. One part is made at a time for all sessions, and an interruption leaves the rest unspoken. Local instances only: its licence is not approved for the hosted service.
- OpenAI is used for speech-to-text only: its text-to-speech models end on 2027-01-06, and the replacement may not read a checked sentence word for word (D087).

## 7. Customer keys

```mermaid
sequenceDiagram
  participant A as Admin
  participant API
  participant G as SSRF-safe client
  participant P as Provider
  participant DB
  A->>API: Provider, key, optional endpoint
  API->>G: Test connection
  G->>G: Resolve, block private ranges, pin address
  G->>P: Minimal request, no redirects
  P-->>API: Models and capabilities
  API->>API: Encrypt with AES-256-GCM
  API->>DB: Ciphertext, nonce, key version
  API-->>A: Masked key and features unlocked
```

- The master key lives outside the database and its backups. Losing it means every customer re-enters their keys.
- Voice stays off until speech-to-text, LLM and text-to-speech all work.
- A key is saved only if its connection test passes. The test lists models and never generates.
- Master-key rotation: new key and version in the settings, old key kept, then `rotate-keys`. Backups made before it still need the old key.
- Private endpoints are allowed only when the deployment flag marks the instance local or self-hosted.
- **Provider gate:** every outside call, key tests included, needs a permit that only `providers/gate.py` can make. It checks `strict_local_only` and the allowed providers each time, so switching strict mode on stops the next page. Only the provider adapters send requests, through the SSRF-safe client; a POST is tried on another address only if the connection was refused.
- **Images:** a model is marked as reading images from the provider's list (OpenRouter, Gemini) or from its name (OpenAI, which lists none).
- **Voices (D137):** kept with each speaking model, inside `provider_keys.models`. Only the chosen model's voices are offered and accepted. When the provider publishes none for a model, the name is optional and is left out of the request when empty.
- **Provider errors (D139):** the member sees one of our codes. The log gets the provider, model, HTTP status, our code and the provider's own words, without any word that holds a piece of the key or occurs in the text that was sent. For sound and images only the provider's error codes.

## 8. Targets

| Item | Target |
|---|---|
| OCR page cap | 2,000 pages per workspace per month, operator adjustable |
| Speech end to first audio | about 2 s typical, 3.5 s at the 95th percentile. Missed: 9.8 s and 17.4 s with the judge (section 9), accepted for v1. Not measured in standard mode |
| Recovery | lose at most 1 hour of data, online within 4 hours |

## 9. What v1 measures
Details and limits are in `MEMORY.md`. The sentences are invented, and the judge's are the tuning part of the sets, so these are not promises about real documents.

**The rows about false sentences, attacks, blocked sentences and delays were measured with the judge, so they hold for strict mode only.** Standard mode, the v1 default, has no such numbers.

| Item | Result | Entry |
|---|---|---|
| False sentences let through by `gemini-3.8-flash`, low thinking | 0 of 833, and 0 of 18 in the last check | F045, F048 |
| Attacks in a document let through | 0 of 48 | F045 |
| True sentences blocked | 1 of 674; 1 of 18 when checked one at a time | F045, F048 |
| Delay of the check of a written answer | 3.6 s typical, 4.8 s at the 95th percentile; accepted | F045, D128 |
| Speech end to first audio of the answer, at the server | 9.8 s typical, 17.4 s at the 95th percentile, 11 turns; accepted | F049, D130 |
| Search on held-out questions | the right passage among the first five for 36 of 36 | F048 |
| `strict_local_only` | no outside call in either mode; in strict mode every question is refused, because no local model has met the marks (`Qwen3.5-4B`: 9.3% false in English, 3 of 26 attacks) | F046, F048 |
| PDF and Word tables | our own reader; Docling was dropped at the license check | F047, D129 |

## 10. Open choices

| Choice | Decide in |
|---|---|
| Vision models for Arabic scans: a first comparison on synthetic pages is in `MEMORY.md` (D057). Repeat it on real public scans | Phase 7 |
| Embedding model: BGE-M3 on ONNX Runtime is built (D060); kept after the Actions benchmark (D064); 5 passages a second is a Phase 7 target | Phase 3D, decided |
| Server vendor, and whether storage runs SeaweedFS or RustFS | Phase 7 |

v1 defines interfaces for realtime voice and sign-in providers but ships no v2 implementation.
