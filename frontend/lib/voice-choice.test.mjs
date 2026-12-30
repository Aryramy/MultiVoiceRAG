import assert from "node:assert/strict";
import { test } from "node:test";
import { keptVoice, voiceField } from "./voice-choice.ts";

const voices = { "a/speak": ["Nova", "Orus"], "b/speak": ["Orus", "Tara"], "c/open": [], "d/old": null };

test("only the voices of the chosen model are offered", () => {
  assert.deepEqual(voiceField(voices, "a/speak"), { how: "pick", voices: ["Nova", "Orus"] });
  assert.deepEqual(voiceField(voices, "b/speak"), { how: "pick", voices: ["Orus", "Tara"] });
});

test("a model without published voices never shows an empty list to pick from", () => {
  assert.deepEqual(voiceField(voices, "c/open"), { how: "type" });
});

test("a list saved before voices were kept for each model asks for a new test", () => {
  assert.deepEqual(voiceField(voices, "d/old"), { how: "test" });
});

test("without a listed model there is nothing to pick", () => {
  for (const model of [null, "gone"]) {
    assert.deepEqual(voiceField(voices, model), { how: "pick", voices: [] });
  }
  assert.deepEqual(voiceField(undefined, "a/speak"), { how: "pick", voices: [] });
});

test("changing the model keeps only a voice it has too", () => {
  assert.equal(keptVoice(voices, "b/speak", "Orus"), "Orus");
  for (const model of ["b/speak", "c/open", "d/old", null]) {
    assert.equal(keptVoice(voices, model, "Nova"), null);
  }
  assert.equal(keptVoice(voices, "a/speak", null), null);
});
