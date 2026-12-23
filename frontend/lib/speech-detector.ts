/** Decides, from loudness alone, when a member starts and stops speaking in hands-free mode.
 *
 * No speech model: none has training data we could verify (MEMORY.md D089). So loud, uneven noise
 * and other people's voices can still count as speech; push-to-talk is there for noisy places.
 * Loudness comes after the browser's own noise and echo filters.
 */

/** The voice worker keeps the last 800 ms before it is told that speech started, so a start must
 * be reported well within that, or the first word is cut. */
const START_MS = 120;
/** From the end of a question to the end of its answer, a start throws the answer away. So a cough
 * or a key press must not count, and speech, which has short dips, still must. */
const START_OVER_ANSWER_MS = 400;
const LONGEST_DIP_MS = 100;
const LOUD_SHARE = 0.7;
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
  private loudFor = 0;
  private before = 0;
  private lastLoud = 0;
  private startedAt = 0;

  /** `at` is in milliseconds and only goes up. `answering`: an answer is being made or
   * played. */
  hear(level: number, at: number, answering: boolean): SpeechChange {
    const step = at - this.before;
    this.before = at;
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
      if (!answering || at - this.lastLoud > LONGEST_DIP_MS) this.loudSince = null;
      return null;
    }
    this.lastLoud = at;
    if (this.loudSince === null) {
      this.loudSince = at;
      this.loudFor = 0;
    } else this.loudFor += step;
    const length = at - this.loudSince;
    if (length < (answering ? START_OVER_ANSWER_MS : START_MS)) return null;
    if (this.loudFor < length * LOUD_SHARE) return null;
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
