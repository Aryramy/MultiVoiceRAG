import type { Citation } from "@/lib/api";

/** Sources that share a line, in the order of the answer. `first` stands for all of them. */
export type SourceLine = { first: Citation; citations: Citation[] };

function lines(citations: Citation[], place: (citation: Citation) => unknown[]): SourceLine[] {
  const found = new Map<string, SourceLine>();
  for (const citation of citations) {
    // A removed source has no title or page to tell it from another one.
    const key = JSON.stringify(citation.available ? place(citation) : null);
    const line = found.get(key);
    if (line) line.citations.push(citation);
    else found.set(key, { first: citation, citations: [citation] });
  }
  return [...found.values()];
}

/** One line for each page or sheet, however many of its passages the answer cites. */
export const byPage = (citations: Citation[]) =>
  lines(citations, (c) => [c.document_id, c.title, c.sheet, c.page_start, c.page_end]);

/** One line for each document. */
export const byDocument = (citations: Citation[]) =>
  lines(citations, (c) => [c.document_id, c.title]);
