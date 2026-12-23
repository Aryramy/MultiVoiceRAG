---
paths:
  - "backend/app/api/**"
  - "backend/app/core/**"
  - "backend/app/db/**"
  - "backend/app/adapters/**"
  - "backend/app/providers/**"
  - "backend/migrations/**"
  - "backend/tests/**"
  - "frontend/**"
  - "infra/**"
  - ".github/**"
---

# Keys and security

## Workspace isolation
- Take the workspace from the verified session and membership, never from a request body alone.
- Every tenant table has `workspace_id`, app-level scoping and forced row-level security. Add all three in the same change, with a cross-workspace test.
- A missing workspace or role raises an error. Never fall back to unfiltered access.
- Background jobs carry a workspace ID and set it before any query.
- Return "not found" for another workspace's records, so their existence is not revealed.
- The API enforces permissions. Hiding a button is not access control.

## Customer keys
- Encrypt with AES-256-GCM, a fresh random nonce each time, and the workspace and key record IDs as associated data.
- Store the key version. Keep the master key out of the database, repository and backups.
- Decrypt only when calling the provider. Never cache plaintext keys in Valkey or on disk.
- Responses show a masked key only. There is no endpoint to reveal a saved key.
- Provider errors are cleaned before logging or display, because they can echo keys.
- Changing a custom endpoint requires entering the key again, so a saved key cannot be sent to a new address.
- `workspaces.strict_local_only` blocks every outside AI call: LLM, speech, embeddings and OCR. Every code path that makes one must check it (enforced from Phase 3C).

## Admin-supplied endpoints
- Use the SSRF-safe client only: HTTPS, no redirects, no credentials in the URL, strict time and size limits.
- Resolve the name, reject it if any address is not public, then connect to the checked address. Keep certificate checks on the original host name.
- Cover IPv4, IPv6, IPv4-mapped IPv6 and cloud metadata addresses.
- Private addresses are allowed only when the deployment flag marks the instance local or self-hosted. The hosted service must refuse to start with that flag set.

## Sign-in
- Use the chosen library. Do not write password hashing or session handling by hand.
- Admins sign in with email and password only (no two-step sign-in or TOTP). Limit repeated attempts. Invitation and reset links expire and work once.
- Removing a member or changing their role takes effect immediately.

## Logs
- Log IDs, counts, timings and error codes. Never log keys, tokens, document text, questions or answers.
- Audit every admin change: actor, action, target and time.
