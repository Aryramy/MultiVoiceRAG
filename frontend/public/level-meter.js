// Runs in the browser's audio thread, so it keeps time when the tab is in the background. It
// reports how loud the microphone is and nothing else: no sound leaves it.
class LevelMeter extends AudioWorkletProcessor {
  constructor() {
    super();
    this.sum = 0;
    this.count = 0;
  }

  process([input]) {
    const samples = input[0];
    // No input for a moment counts as silence.
    if (samples) for (const sample of samples) this.sum += sample * sample;
    this.count += samples ? samples.length : 128;
    if (this.count >= sampleRate / 50) {
      this.port.postMessage({
        level: Math.sqrt(this.sum / this.count),
        at: (currentFrame / sampleRate) * 1000,
      });
      this.sum = 0;
      this.count = 0;
    }
    return true;
  }
}

registerProcessor("level-meter", LevelMeter);
