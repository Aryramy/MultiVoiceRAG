import assert from "node:assert/strict";
import { test } from "node:test";
import { byDocument, byPage } from "./source-list.ts";

const cite = (marker, page, more = {}) => ({
  id: `c${marker}`,
  marker,
  document_id: "menu",
  title: "Menu.pdf",
  sheet: null,
  page_start: page,
  page_end: page,
  available: true,
  ...more,
});
const markers = (found) => found.map((line) => line.citations.map((c) => c.marker));

test("a page is listed once, with all of its passages in order", () => {
  const cited = [cite(2, 1), cite(4, 1), cite(7, 2), cite(5, 1), cite(11, 3)];
  assert.deepEqual(markers(byPage(cited)), [[2, 4, 5], [7], [11]]);
  assert.deepEqual(markers(byDocument(cited)), [[2, 4, 7, 5, 11]]);
});

test("other documents, sheets and page ranges stay apart", () => {
  const cited = [
    cite(1, 1),
    cite(2, 1, { document_id: "other", title: "Menu.pdf" }),
    cite(3, 1, { page_end: 2 }),
    cite(4, 1, { sheet: "Prices" }),
    cite(5, 1, { sheet: "Rooms" }),
  ];
  assert.deepEqual(markers(byPage(cited)), [[1], [2], [3], [4], [5]]);
  assert.deepEqual(markers(byDocument(cited)), [[1, 3, 4, 5], [2]]);
});

test("removed sources share one line and never join one that can be opened", () => {
  const gone = { id: null, document_id: null, title: null, available: false };
  const cited = [cite(1, 1, gone), cite(2, 1), cite(3, 2, gone)];
  assert.deepEqual(markers(byPage(cited)), [[1, 3], [2]]);
  assert.deepEqual(markers(byDocument(cited)), [[1, 3], [2]]);
});

test("no sources, no lines", () => {
  assert.deepEqual(byPage([]), []);
});
