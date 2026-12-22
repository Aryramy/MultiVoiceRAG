/** Decides, from loudness alone, when a member starts and stops speaking in hands-free mode.
 *
 * No speech model: none has training data we could verify (MEMORY.md D089). So loud, uneven noise
 * and other people's voices can still count as speech; push-to-talk is there for noisy places.
 * Loudness comes after the browser's own noise and echo filters.
 */

/** The voice worker keeps the last 500 ms before it is told that speech started, so a start must
 * be reported well within that, or the first word is cut. */
const START_MS = 120;
/** While an answer is playing, some of it can come back through the microphone. */
const START_OVER_ANSWER_MS = 240;
/** Silence that ends a question. Longer cuts fewer slow speakers off, and delays every answer. */
const END_MS = 700;
/** The API refuses more than 60 seconds. */
const LONGEST_MS = 55_000;
/** Steady noise becomes the background after this long. Speech has a quiet moment sooner. */
const BACKGROUND_MS = 3_000;

/** Loudness is the root mean square of samples from -1 to 1. */
const QUIETEST_SPEECH = 0.01;
const QUIETEST_SPEECH_OVER_ANSWER = 0.02;
const TIMES_BACKGROUND = 3;
/** Speech goes on at a lower loudness than it takes to start it, so it is not chopped up. */
const KEEP_GOING = 0.6;

export type SpeechChange = "start" | "end" | null;

export class SpeechDetector {
  speaking = false;
  private recent: { at: number; level: number }[] = [];
  private loudSince: number | null = null;
  private lastLoud = 0;
  private startedAt = 0;

  /** `at` is in milliseconds and only goes up. `answering`: an answer is being played. */
  hear(level: number, at: number, answering: boolean): SpeechChange {
    this.recent.push({ at, level });
    while (this.recent[0].at < at - BACKGROUND_MS) this.recent.shift();
    const background = this.recent.reduce((low, r) => Math.min(low, r.level), Infinity);
    const quietest = answering ? QUIETEST_SPEECH_OVER_ANSWER : QUIETEST_SPEECH;
    const needed = Math.max(quietest, background * TIMES_BACKGROUND);

    if (this.speaking) {
      if (level >= needed * KEEP_GOING) this.lastLoud = at;
      if (at - this.lastLoud < END_MS && at - this.startedAt < LONGEST_MS) return null;
      this.speaking = false;
      this.loudSince = null;
      return "end";
    }
    if (level < needed) {
      this.loudSince = null;
      return null;
    }
    this.loudSince ??= at;
    if (at - this.loudSince < (answering ? START_OVER_ANSWER_MS : START_MS)) return null;
    this.speaking = true;
    this.startedAt = at;
    this.lastLoud = at;
    return "start";
  }

  /** For a change of mode. Says nothing about speech that was going on. */
  reset(): void {
    this.speaking = false;
    this.loudSince = null;
    this.recent = [];
  }
}
