# Architecture

The v1 design as approved on 2026-12-20. Changing a locked decision needs the user's approval and an entry in `MEMORY.md`.

## 1. Locked decisions

| Area | v1 decision | Accepted trade-off |
|---|---|---|
| Hosting | Own servers in Europe, Docker Compose | We own patching, monitoring and recovery |
| Files and backups | Managed S3-compatible bucket in Europe | The one exception to own servers |
| Tenancy | Operator creates each workspace and invoices manually | No self-serve sign-up |
| Keys | Workspace admin supplies LLM, speech-to-text and text-to-speech keys; no platform fallback | Nothing works until a key is added; voice may need a second provider |
| Platform-paid | OCR, embeddings, servers, storage | Needs hard caps per workspace |
| Local models | Only when a deployment flag marks the instance local or self-hosted | Hosted customers cannot use laptop models |
| Users | Invited and signed in, with per-user quotas | No public widget |
| Sign-in | Established library, email invitation and password; two-step sign-in required for admins | No single sign-on |
| Sensitive data | Identifiable patient records prohibited by terms and confirmed at upload | No automatic detection |
| Documents | PDF, DOCX, TXT, Markdown; up to 1,000 pages or 200 MB | Other formats wait |
| OCR | Managed service on our account; estimate first; cached by file hash within a workspace | Vendor sees scanned pages and must be disclosed |
| Embeddings | One self-hosted multilingual model for every workspace | Slow bulk indexing without a GPU |
| Voice | Cascaded, over self-hosted LiveKit; hands-free, push-to-talk, interruption | No realtime speech-to-speech |
| Arabic voice | Beta. Understands MSA, targets Gulf, replies in MSA | No Gulf support promise until a fluent speaker signs off |
| Grounding | Refuse on weak evidence; check each sentence before output | Subtle errors can still pass |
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
    A --> R[(Redis)]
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
  A --> S3[(S3-compatible bucket)]
  IW --> S3
  IW --> OCR[OCR service]
  A --> LLM[Customer's LLM provider]
  VW --> SP[Customer's speech providers]
```

- PostgreSQL, Qdrant and Redis are never exposed to the internet.
- Voice workers use the authenticated API and hold no database credentials.
- If the voice server fails, text chat keeps working.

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
| Jobs | In-process worker, jobs in the database | Redis queue, same job records |
| Files | `var/` folder | S3-compatible bucket |
| Embeddings | Fake by default, real model on request | Embedding service |
| Voice | LiveKit Cloud test project, outbound only | Self-hosted LiveKit |

Embedded Qdrant allows one process at a time, so the local API and worker share a process. The job table is the source of truth in both environments; Redis only delivers work.

## 4. Multi-tenant schema

Every table marked T has `workspace_id`, app-level scoping and forced row-level security. Built so far: `users` to `invitations`, `provider_keys` and `audit_logs`; the rest arrive with their phase.

```mermaid
erDiagram
  WORKSPACE ||--o{ MEMBERSHIP : has
  USER ||--o{ MEMBERSHIP : holds
  WORKSPACE ||--|| PRESET : uses
  WORKSPACE ||--o{ PROVIDER_KEY : owns
  WORKSPACE ||--o{ DOCUMENT : owns
  DOCUMENT ||--o{ PAGE : contains
  DOCUMENT ||--o{ CHUNK : contains
  DOCUMENT ||--o{ INGESTION_JOB : processed_by
  WORKSPACE ||--o{ CONVERSATION : owns
  CONVERSATION ||--o{ MESSAGE : contains
  MESSAGE ||--o{ CITATION : has
  CHUNK ||--o{ CITATION : supports
```

| Table | T | Key fields |
|---|---|---|
| `users` | | email, password hash, encrypted two-step secret, operator flag |
| `access_tokens`, `recovery_codes`, `sign_in_attempts` | | hashes only; sessions, two-step recovery, attempt limits |
| `workspaces` | Own policy | name, allowed providers (empty means all); later status, limits, retention days |
| `memberships` | T | user, role (`admin`, `staff`, `client`); quota in Phase 4 |
| `invitations` | T | email, role, token hash, expiry |
| `presets` | T | persona, disclaimer, strictness, branding, starter prompts |
| `provider_keys` | T | provider, endpoint, encrypted key (nonce included), key version, last 4 characters, models, voices, last test; one per provider |
| `documents` | T | file hash, visibility, language, state, pages processed and total |
| `pages` | T | original text, source (`text` or `ocr`), quality, content hash |
| `chunks` | T | original text, normalised text, page range, vector ID |
| `ingestion_jobs` | T | state, next page, attempts, lease expiry, error code |
| `ocr_cache` | T | file hash, page, engine, result |
| `conversations`, `messages`, `citations` | T | user, text, language, refusal reason, source |
| `answer_reports` | T | message, reporter, reason |
| `usage_events` | T | user, kind, quantity, latency, provider |
| `audit_logs` | T | actor, action, target, time; never secrets |
| `deletion_ledger` | T | target, requested, completed; copied outside backups |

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
| Set a workspace's allowed providers | Operator only | No | No |
| See own conversations | Yes | Yes | Yes |
| See others' conversations | Reported answers only | No | No |

`public` means everyone in the workspace, not the internet. The operator has no in-app access to customer content. Old citations are checked against current permissions when opened.

### Sign-in

- fastapi-users handles password hashing, password checks, reset links and session storage. pyotp handles authenticator codes.
- The browser cookie is HTTP-only. The database holds only a hash of it.
- Admins and operators cannot use a session until the second step is done. The session token is replaced at that point.
- Membership is checked on every request, so removal and role changes apply at once.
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

- Progress is saved after every batch. Writes are repeatable, so a restarted worker resumes safely.
- The old version stays searchable until the replacement is complete. v1 offers no rollback.
- **Deletion:** search access ends at once. Files, text, vectors and OCR cache go within 24 hours, backups within 30 days. The deletion ledger is replayed after every restore.

## 6. Answering (text and voice)

```mermaid
sequenceDiagram
  participant U as User
  participant V as Voice worker
  participant A as API
  participant S as Search
  participant L as LLM
  U->>V: Speech (voice only)
  V->>A: Final transcript
  Note over U,A: Text chat sends directly to the API
  A->>S: Query, workspace, role
  S-->>A: Passages and scores
  alt Evidence is weak
    A-->>U: Refusal in the user's language
  else Evidence is strong
    A->>L: Question and passages
    loop Each sentence
      L-->>A: Sentence with citations
      A->>A: Check citations, numbers, names, meaning
      alt Passes
        A-->>V: Verified sentence
        V-->>U: Speech
      else Fails
        A-->>U: Stop and say the rest could not be confirmed
      end
    end
  end
```

- Search combines dense and keyword results. Evidence thresholds are tuned on a bilingual test set, not guessed.
- The sentence check makes no extra LLM call.
- Greetings skip search and cannot make factual claims.
- Interruption cancels speech, generation and queued sentences. The transcript records only what was played.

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

## 8. Targets

| Item | Target |
|---|---|
| OCR allowance | 2,000 pages per workspace per month, operator adjustable |
| Speech end to first audio | about 2 s typical, 3.5 s at the 95th percentile; to be measured |
| Recovery | lose at most 1 hour of data, online within 4 hours |

## 9. Open choices

| Choice | Decide in |
|---|---|
| OCR service: compare Google and Azure on Arabic scans and tables | Phase 3 |
| Embedding model: BGE-M3 is the first candidate; measure Arabic quality and CPU speed | Phase 3 |
| Server and bucket vendors | Phase 7 |

v1 defines interfaces for realtime voice and sign-in providers but ships no v2 implementation.
