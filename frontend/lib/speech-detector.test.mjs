// Run with `npm test`. Node runs the TypeScript file itself, so no test package is needed.
import assert from "node:assert/strict";
import { test } from "node:test";
import { SpeechDetector } from "./speech-detector.ts";

const STEP = 20;

/** Plays [milliseconds, loudness] parts and returns the changes as [name, time]. */
function play(parts, { answering = false, detector = new SpeechDetector() } = {}) {
  const changes = [];
  let at = 0;
  for (const [length, loudness] of parts) {
    for (const end = at + length; at < end; at += STEP) {
      const level = typeof loudness === "function" ? loudness(at) : loudness;
      const change = detector.hear(level, at, answering);
      if (change) changes.push([change, at]);
    }
  }
  return changes;
}

/** Syllables: loud, with a short dip every 200 ms, as speech has. */
const speech = (at) => (at % 200 < 40 ? 0.004 : 0.08);

test("speech starts soon enough for its first word, and ends after a pause", () => {
  const changes = play([[1000, 0.002], [2000, speech], [2000, 0.002]]);
  assert.deepEqual(changes.map(([name]) => name), ["start", "end"]);
  // The worker keeps 800 ms from before the start. Dips delay it, but not by that much.
  assert.ok(changes[0][1] - 1000 < 300, `started after ${changes[0][1] - 1000} ms`);
  const pause = changes[1][1] - 3000;
  assert.ok(pause >= 660 && pause <= 760, `ended after ${pause} ms`);
});

test("silence and quiet noise are not speech", () => {
  assert.deepEqual(play([[5000, 0], [5000, 0.006]]), []);
});

test("a click or a knock is not speech", () => {
  assert.deepEqual(play([[1000, 0.002], [80, 0.5], [1000, 0.002], [80, 0.5], [1000, 0.002]]), []);
});

test("a pause for thought does not end the question", () => {
  const changes = play([[500, 0.002], [1000, speech], [500, 0.002], [1000, speech], [1500, 0.002]]);
  assert.deepEqual(changes.map(([name]) => name), ["start", "end"]);
});

test("steady noise that starts suddenly becomes the background, and speech over it is heard", () => {
  const detector = new SpeechDetector();
  const fan = play([[1000, 0.002], [9000, 0.03]], { detector });
  assert.deepEqual(fan.map(([name]) => name), ["start", "end"]);
  assert.ok(fan[1][1] < 6000);
  const over = [];
  for (let at = 10_000; at < 13_000; at += STEP) {
    const level = at < 11_500 ? (at % 200 < 40 ? 0.03 : 0.2) : 0.03;
    const change = detector.hear(level, at, false);
    if (change) over.push(change);
  }
  assert.deepEqual(over, ["start", "end"]);
});

test("a faint echo of the answer does not interrupt it, but a voice does", () => {
  assert.deepEqual(play([[500, 0.002], [3000, 0.015]], { answering: true }), []);
  const voice = play([[500, 0.002], [1000, speech]], { answering: true });
  assert.equal(voice[0][0], "start");
  assert.ok(voice[0][1] - 500 < 600, "well within what the worker keeps");
});

test("a cough, a breath or typing does not throw an answer away", () => {
  assert.deepEqual(play([[500, 0.002], [340, 0.3], [2000, 0.002]], { answering: true }), []);
  const coughs = [[500, 0.002], [300, 0.3], [200, 0.002], [300, 0.3], [2000, 0.002]];
  assert.deepEqual(play(coughs, { answering: true }), []);
  const typing = (at) => (at % 160 < 60 ? 0.2 : 0.004);
  assert.deepEqual(play([[500, 0.002], [5000, typing]], { answering: true }), []);
});

test("speaking for a very long time ends before the API's limit", () => {
  const changes = play([[500, 0.002], [58_000, speech]]);
  assert.equal(changes[1][0], "end");
  assert.ok(changes[1][1] - changes[0][1] <= 55_000);
});

test("a change of mode forgets speech that was going on", () => {
  const detector = new SpeechDetector();
  play([[500, 0.002], [500, 0.1]], { detector });
  assert.equal(detector.speaking, true);
  detector.reset();
  assert.equal(detector.speaking, false);
  assert.equal(detector.hear(0.002, 5000, false), null);
});
