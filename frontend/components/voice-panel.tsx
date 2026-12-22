"use client";

import { type KeyboardEvent, useEffect, useId, useRef, useState } from "react";
import { ErrorText, useText } from "@/components/ui";
import type { VoiceClient } from "@/lib/voice-client";
import { type VoiceMessage, type VoiceMode, voiceModes } from "@/lib/voice-messages";

type Phase = "off" | "connecting" | "on";
type Doing = "listening" | "thinking" | "speaking";

/** Starts and ends a voice session and shows what it is doing. The words themselves go to
 * `onMessage`, which must stay the same function for the whole session. */
export function VoicePanel({
  workspaceId,
  conversationId,
  disabled,
  onMessage,
  onOpenChange,
}: {
  workspaceId: string;
  conversationId: string | null;
  disabled: boolean;
  onMessage: (message: VoiceMessage) => void;
  onOpenChange: (open: boolean) => void;
}) {
  const { locale, t } = useText();
  const [phase, setPhase] = useState<Phase>("off");
  const [mode, setMode] = useState<VoiceMode>("hands_free");
  const [hearing, setHearing] = useState(false);
  const [doing, setDoing] = useState<Doing>("listening");
  const [notHeard, setNotHeard] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const client = useRef<VoiceClient | null>(null);
  // Counts sessions, so that one that was cancelled while it loaded never starts.
  const session = useRef(0);
  const id = useId();

  useEffect(
    () => () => {
      session.current += 1;
      void client.current?.close();
    },
    [],
  );

  const told = (message: VoiceMessage) => {
    if (message.type === "not_heard") setNotHeard(true);
    if (message.type === "say") setDoing(message.number > 0 ? "speaking" : "thinking");
    else if (message.type === "heard") setDoing("thinking");
    else if (message.type !== "ready") setDoing("listening");
    onMessage(message);
  };

  const ended = (code: string | null) => {
    client.current = null;
    setPhase("off");
    setHearing(false);
    setError(code);
    onOpenChange(false);
  };

  const start = async () => {
    const mine = ++session.current;
    setPhase("connecting");
    setError(null);
    setNotHeard(false);
    setDoing("listening");
    onOpenChange(true);
    let created: VoiceClient;
    try {
      const { VoiceClient } = await import("@/lib/voice-client");
      if (mine !== session.current) return;
      created = new VoiceClient(workspaceId, mode, {
        onMessage: told,
        onHearing: (now) => {
          setHearing(now);
          setNotHeard(false);
          setDoing(now ? "listening" : "thinking");
        },
        onEnd: ended,
      });
    } catch {
      return ended("voice_unreachable");
    }
    client.current = created;
    await created.start(conversationId, locale);
    if (client.current === created) setPhase("on");
  };

  const stop = () => {
    session.current += 1;
    if (client.current) void client.current.close();
    else ended(null);
  };

  const choose = (next: VoiceMode) => {
    setMode(next);
    client.current?.setMode(next);
  };

  const press = () => client.current?.press();
  const release = () => client.current?.release();
  const talkKey = (event: KeyboardEvent) => event.key === " " || event.key === "Enter";

  const status = hearing
    ? t("voiceHearing")
    : doing === "thinking"
      ? t("voiceThinking")
      : doing === "speaking"
        ? t("voiceSpeaking")
        : notHeard
          ? t("voiceNotHeard")
          : mode === "hands_free"
            ? t("voiceSpeakNow")
            : t("voiceHoldToSpeak");

  return (
    <div className="voice" role="group" aria-labelledby={`${id}-title`}>
      <h3 id={`${id}-title`}>{t("voiceTitle")}</h3>
      <p className="muted">
        <span className="badge">{t("betaLabel")}</span> {t("voiceArabicBeta")}
      </p>
      <fieldset className="modes">
        <legend>{t("voiceMode")}</legend>
        {voiceModes.map((each) => (
          <label key={each}>
            <input
              type="radio"
              name={`${id}-mode`}
              checked={mode === each}
              onChange={() => choose(each)}
            />
            {t(`voiceMode_${each}`)}
          </label>
        ))}
      </fieldset>
      <p className="muted">{t(`voiceModeHint_${mode}`)}</p>
      <ErrorText code={error} />
      <p role="status" className={hearing ? "hearing" : undefined}>
        {phase === "connecting" ? t("voiceConnecting") : phase === "on" ? status : ""}
      </p>
      <div className="actions">
        {phase === "off" && (
          <button type="button" disabled={disabled} onClick={() => void start()}>
            {t("voiceStart")}
          </button>
        )}
        {phase === "on" && mode === "push_to_talk" && (
          <button
            type="button"
            className="talk"
            aria-pressed={hearing}
            onPointerDown={(event) => {
              if (event.button !== 0) return;
              // So that letting go outside the button still counts.
              event.currentTarget.setPointerCapture(event.pointerId);
              press();
            }}
            onPointerUp={release}
            onPointerCancel={release}
            onContextMenu={(event) => event.preventDefault()}
            onKeyDown={(event) => {
              if (!talkKey(event)) return;
              event.preventDefault();
              if (!event.repeat) press();
            }}
            onKeyUp={(event) => {
              if (talkKey(event)) release();
            }}
            onBlur={release}
          >
            {t("voiceHold")}
          </button>
        )}
        {phase === "on" && !hearing && doing !== "listening" && (
          <button type="button" className="quiet" onClick={() => client.current?.interrupt()}>
            {t("stopAnswer")}
          </button>
        )}
        {phase !== "off" && (
          <button type="button" className="quiet" onClick={stop}>
            {t("voiceEnd")}
          </button>
        )}
      </div>
    </div>
  );
}
