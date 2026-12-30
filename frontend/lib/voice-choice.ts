/** The voices of one speaking model, as the API lists them for each model. */
type Voices = Record<string, string[] | null>;

/**
 * How to ask for the voice.
 * - `pick`: from the model's own voices. Also while no model is chosen, with nothing to pick.
 * - `type`: the provider publishes no voices for this model, so a name may be typed or left out.
 * - `test`: the key's saved list does not say which voices are this model's.
 */
export type VoiceField = { how: "pick"; voices: string[] } | { how: "type" } | { how: "test" };

export function voiceField(voices: Voices | undefined, model: string | null): VoiceField {
  const own = model === null ? undefined : voices?.[model];
  if (own === null) return { how: "test" };
  if (own === undefined) return { how: "pick", voices: [] };
  return own.length > 0 ? { how: "pick", voices: own } : { how: "type" };
}

/** The voice to keep when the model changes: only one that the new model has too. */
export function keptVoice(
  voices: Voices | undefined,
  model: string | null,
  voice: string | null,
): string | null {
  const field = voiceField(voices, model);
  return voice !== null && field.how === "pick" && field.voices.includes(voice) ? voice : null;
}
