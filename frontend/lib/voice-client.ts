/** The member's side of a voice session: the microphone, the room, and the messages described in
 * backend/app/voice/worker.py. The only file that uses LiveKit. Sound is never kept.
 *
 * Load it with `import()`, so that members who only type do not download it.
 */
import { LogLevel, type RemoteTrack, Room, RoomEvent, setLogLevel, Track } from "livekit-client";
import { api, ApiError } from "@/lib/api";
import { SpeechDetector } from "@/lib/speech-detector";
import type { VoiceMessage, VoiceMode } from "@/lib/voice-messages";

const TOPIC = "voice";
/** The worker takes a waiting session at once, if there is a worker. */
const READY_MS = 20_000;
/** The end of the last word is still on its way when the button is let go. */
const TAIL_MS = 200;
/** The API refuses more than 60 seconds. */
const LONGEST_MS = 55_000;
/** For the API to save what was played before the member left. */
const LAST_WORD_MS = 2_000;

// It can write addresses and tokens to the console.
setLogLevel(LogLevel.silent);

export type VoiceEvents = {
  onMessage: (message: VoiceMessage) => void;
  /** Whether the member is being listened to right now. */
  onHearing: (hearing: boolean) => void;
  /** The session is over. `code` is an error for the screen, or null when the member ended it. */
  onEnd: (code: string | null) => void;
};

function microphoneError(caught: unknown): string {
  const name = caught instanceof DOMException ? caught.name : "";
  if (name === "NotAllowedError" || name === "SecurityError") return "microphone_blocked";
  if (name === "NotFoundError" || name === "OverconstrainedError") return "microphone_missing";
  return "microphone_unavailable";
}

export class VoiceClient {
  private room = new Room({ disconnectOnPageLeave: true });
  private detector = new SpeechDetector();
  private microphone: MediaStreamTrack | null = null;
  private sound: AudioContext | null = null;
  /** Everything sent to the room passes through here. Shut, it lets only silence out. Switching
   * the microphone's own track off is not enough: LiveKit switches it on again. */
  private gate: GainNode | null = null;
  private players: HTMLMediaElement[] = [];
  private sessionPath: string | null = null;
  private workerCame = false;
  private hearing = false;
  /** An answer is being made or played. */
  private answering = false;
  /** From the end of a question to the end of its answer: a sound now could throw it away. */
  private atStake = false;
  private closing = false;
  private ended = false;
  private tail: ReturnType<typeof setTimeout> | undefined;
  private longest: ReturnType<typeof setTimeout> | undefined;
  private settled: (() => void) | null = null;

  constructor(
    private readonly workspaceId: string,
    private mode: VoiceMode,
    private readonly events: VoiceEvents,
  ) {}

  /** Resolves when the member can speak. Every failure is reported through `onEnd`. */
  async start(conversationId: string | null, language: string): Promise<void> {
    try {
      // First, so that a member who says no takes no voice line.
      await this.openMicrophone();
      if (this.closing) return;
      const sending = await this.openGate();
      if (this.closing) return;
      const sessions = `/workspaces/${this.workspaceId}/voice/sessions`;
      const opened = await api<{ id: string; url: string; token: string }>("POST", sessions, {
        conversation_id: conversationId,
        language,
      });
      this.sessionPath = `${sessions}/${opened.id}`;
      if (this.closing) return this.finish(null);
      await this.join(opened.url, opened.token, sending);
    } catch (caught) {
      this.finish(caught instanceof ApiError ? caught.code : "voice_unreachable");
    }
  }

  private async openMicrophone(): Promise<void> {
    // Missing on pages that are not served securely.
    if (!navigator.mediaDevices) throw new ApiError(0, "microphone_unavailable");
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
    } catch (caught) {
      throw new ApiError(0, microphoneError(caught));
    }
    this.microphone = stream.getAudioTracks()[0];
    this.microphone.onended = () => this.finish("microphone_missing");
    if (this.closing) this.microphone.stop();
  }

  /** The track to send, and the meter that hears the microphone in hands-free mode. */
  private async openGate(): Promise<MediaStreamTrack> {
    const context = new AudioContext();
    this.sound = context;
    await context.audioWorklet.addModule("/level-meter.js");
    await context.resume();
    const microphone = context.createMediaStreamSource(new MediaStream([this.microphone!]));
    this.gate = context.createGain();
    this.gate.gain.value = this.mode === "hands_free" ? 1 : 0;
    const out = context.createMediaStreamDestination();
    out.channelCount = 1;
    microphone.connect(this.gate).connect(out);

    const meter = new AudioWorkletNode(context, "level-meter");
    meter.port.onmessage = ({ data }: MessageEvent<{ level: number; at: number }>) => {
      if (this.closing || !this.workerCame || this.mode !== "hands_free") return;
      const change = this.detector.hear(data.level, data.at, this.atStake);
      if (change === "start") this.speechStarted();
      else if (change === "end") this.speechEnded();
    };
    // It gives out silence. Without a destination, browsers may not run it.
    microphone.connect(meter).connect(context.destination);
    return out.stream.getAudioTracks()[0];
  }

  private async join(url: string, token: string, sending: MediaStreamTrack): Promise<void> {
    const { room } = this;
    // The worker's sound arriving is the sign that it is there. Its `ready` message alone is not
    // enough: it is lost when the worker is in the room before the member.
    let there = () => {};
    const ready = new Promise<void>((resolve) => (there = resolve));
    room.on(RoomEvent.TrackSubscribed, (track: RemoteTrack) => {
      if (track.kind !== Track.Kind.Audio) return;
      this.players.push(track.attach());
      this.workerCame = true;
      there();
    });
    room.on(RoomEvent.DataReceived, (data, _from, _kind, topic) => {
      if (topic === TOPIC) this.told(JSON.parse(new TextDecoder().decode(data)) as VoiceMessage);
    });
    // Only the worker is in the room with the member.
    room.on(RoomEvent.ParticipantDisconnected, () => this.finish("voice_ended"));
    room.on(RoomEvent.Disconnected, () => this.finish("voice_ended"));

    await room.connect(url, token);
    if (this.closing) return;
    // `dtx` would leave gaps in the silence that the worker keeps from before a question.
    await room.localParticipant.publishTrack(sending, {
      source: Track.Source.Microphone,
      dtx: false,
    });
    await room.startAudio();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const late = new Promise<never>((_, reject) => {
      timer = setTimeout(() => reject(new ApiError(0, "voice_no_worker")), READY_MS);
      this.settled = () => reject(new ApiError(0, "voice_ended"));
    });
    try {
      await Promise.race([ready, late]);
    } finally {
      clearTimeout(timer);
      this.settled = null;
    }
  }

  private told(message: VoiceMessage): void {
    // A late `done` of an answer that was cut short can come after the next question.
    if (message.type === "say") this.atStake = true;
    if (["not_heard", "failed", "stopped", "done"].includes(message.type)) this.atStake = false;
    if (message.type === "not_heard" || message.type === "done") {
      this.answering = false;
      this.settled?.();
    }
    if (!this.ended) this.events.onMessage(message);
  }

  private tell(type: "speech_start" | "speech_end" | "interrupt"): void {
    const data = new TextEncoder().encode(JSON.stringify({ type }));
    void this.room.localParticipant
      .publishData(data, { reliable: true, topic: TOPIC })
      .catch(() => this.finish("voice_ended"));
  }

  private speechStarted(): void {
    this.hearing = true;
    this.atStake = false;
    this.tell("speech_start");
    this.events.onHearing(true);
  }

  private speechEnded(): void {
    if (!this.hearing) return;
    this.hearing = false;
    this.answering = this.atStake = true;
    this.tell("speech_end");
    this.events.onHearing(false);
  }

  /** The talk button goes down. */
  press(): void {
    if (this.closing || !this.workerCame || this.mode !== "push_to_talk" || this.hearing) return;
    this.open();
    this.speechStarted();
    this.longest = setTimeout(() => this.release(), LONGEST_MS);
  }

  /** The talk button comes up. Only silence is sent from then on. */
  release(): void {
    if (this.mode !== "push_to_talk" || !this.hearing) return;
    clearTimeout(this.longest);
    this.speechEnded();
    this.shutSoon();
  }

  private open(): void {
    clearTimeout(this.tail);
    if (this.gate) this.gate.gain.value = 1;
  }

  private shutSoon(): void {
    clearTimeout(this.tail);
    this.tail = setTimeout(() => {
      if (this.gate) this.gate.gain.value = 0;
    }, TAIL_MS);
  }

  setMode(mode: VoiceMode): void {
    if (mode === this.mode) return;
    clearTimeout(this.longest);
    // What was said so far is still a question.
    this.speechEnded();
    this.mode = mode;
    this.detector.reset();
    if (mode === "push_to_talk") this.shutSoon();
    else this.open();
  }

  /** Stops the answer without asking anything new. */
  interrupt(): void {
    this.atStake = false;
    this.tell("interrupt");
  }

  /** Ends the session. The microphone is off at once; the last answer is saved as far as it was
   * played. */
  async close(): Promise<void> {
    if (this.closing) return;
    this.closing = true;
    this.microphone?.stop();
    for (const player of this.players) player.muted = true;
    if (this.answering && !this.settled) {
      const saved = new Promise<void>((resolve) => (this.settled = resolve));
      this.interrupt();
      await Promise.race([saved, new Promise((resolve) => setTimeout(resolve, LAST_WORD_MS))]);
    }
    this.settled?.();
    this.finish(null);
  }

  private finish(code: string | null): void {
    if (this.ended) return;
    this.ended = this.closing = true;
    clearTimeout(this.tail);
    clearTimeout(this.longest);
    this.microphone?.stop();
    for (const player of this.players) player.remove();
    void this.sound?.close().catch(() => {});
    void this.room.disconnect().catch(() => {});
    // Leaving the room tells the worker, which ends the session. Nobody else would end this one.
    if (this.sessionPath && !this.workerCame) void api("DELETE", this.sessionPath).catch(() => {});
    this.events.onEnd(code);
  }
}
