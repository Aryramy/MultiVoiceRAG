---
paths:
  - "backend/app/ingestion/**"
  - "backend/app/adapters/**"
  - "backend/app/rag/**"
  - "backend/tests/**"
  - "frontend/**"
---

# Arabic and large documents

## Uploads
- Accept PDF, DOCX, TXT and Markdown, up to 1,000 pages or 200 MB. Enforce size while streaming, not afterwards.
- Check the file's actual content, not just its extension.
- For DOCX, limit entry count, expanded size and compression ratio, and disable external XML entities.
- Build storage paths from generated IDs. Never use the uploaded file name in a path.
- Require the patient-data confirmation before processing.

## Processing
- Never load a whole file or all its pages into memory. Work in small page batches.
- Save progress after each batch. Writes are repeatable, so a retry creates no duplicates.
- Workers hold a time-limited lease, so a crashed worker's job can be picked up.
- Keep the old version searchable until its replacement is complete.
- Show real progress as pages processed out of total, and a clear reason when paused or failed.

## Text quality
- Text being present does not make it usable. Check for reversed Arabic, presentation-form characters, broken encoding and very low text.
- Send only bad pages to OCR, not the whole file.

## OCR
- Show the page estimate and get admin approval first. Reserve the allowance before starting and return what is unused.
- Cache by file hash, page and engine, within one workspace only. Sharing it would reveal that another customer has the same file.
- Keep table rows, columns and reading order. Mark low-confidence pages for the admin.

## Arabic search text
- Keep the original text unchanged for display, citations and LLM input. Use normalised text for keyword search only.
- Normalise presentation forms, diacritics, tatweel, alef forms and digits. Apply the same function to documents and questions.
- Test any change to normalisation against the bilingual test set. Over-merging letters changes meaning.

## Interface
- Use logical layout properties such as start and end, not left and right.
- Set direction per message, because conversations mix languages. Isolate embedded names, numbers and links.

## Laptop limits
- Local tests use small files, one worker and fake embeddings. Mark real-model tests so they run only on request.
- The 1,000-page test with simulated OCR runs in GitHub Actions. The real scan runs in Phase 7.
- Embedded Qdrant allows one process and small sets only. Never conclude anything about production speed from it.
