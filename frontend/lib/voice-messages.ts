export type VoiceMode = "hands_free" | "push_to_talk";
export const voiceModes: VoiceMode[] = ["hands_free", "push_to_talk"];

/** What the voice worker tells the member (backend app/voice/protocol.py, without the audio). */
export type VoiceMessage =
  | { type: "ready" }
  | { type: "not_heard" }
  | { type: "heard"; conversation_id: string; text: string }
  /** Number 0 is the "checking the documents" phrase, not part of the answer. */
  | { type: "say"; number: number; text: string }
  | { type: "failed"; code: string }
  | { type: "stopped" }
  | { type: "done"; message_id: string | null };
