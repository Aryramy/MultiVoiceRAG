"use client";

import { type FormEvent, useCallback, useEffect, useState } from "react";
import { ErrorText, useAction, useText } from "@/components/ui";
import {
  api,
  type Provider,
  type VoiceChoice,
  type VoiceSettings as Settings,
} from "@/lib/api";
import type { Key } from "@/lib/i18n";
import { keptVoice, voiceField } from "@/lib/voice-choice";

type Chosen = Omit<Settings, "choices" | "local_speaker">;

/** The models that hear questions and read answers aloud. The API checks every choice. */
export function VoiceSettings({ id }: { id: string }) {
  const { t } = useText();
  const { busy, error, run } = useAction();
  const [choices, setChoices] = useState<VoiceChoice[] | null>(null);
  const [chosen, setChosen] = useState<Chosen | null>(null);
  const [localSpeaker, setLocalSpeaker] = useState(false);
  const [saved, setSaved] = useState(false);
  const path = `/workspaces/${id}/voice/settings`;

  const apply = ({ choices: found, local_speaker: local, ...rest }: Settings) => {
    setChoices(found);
    setLocalSpeaker(local);
    setChosen(rest);
  };
  const load = useCallback(async () => apply(await api<Settings>("GET", path)), [path]);
  useEffect(() => {
    void run(load);
  }, [load, run]);

  if (!choices || !chosen) {
    return (
      <section>
        <h2>{t("voiceSettings")}</h2>
        <ErrorText code={error} />
      </section>
    );
  }

  const change = (values: Partial<Chosen>) => {
    setSaved(false);
    setChosen({ ...chosen, ...values });
  };
  const gemini = chosen.stt_provider === "gemini" || chosen.tts_provider === "gemini";
  const hears = choices.filter((choice) => choice.stt_models.length > 0);
  const speaks = choices.filter((choice) => choice.tts_models.length > 0);
  const speaker = speaks.find((choice) => choice.provider === chosen.tts_provider);
  // Its own site still shows speaking models, so its absence is explained (D087, D142).
  const openaiListensOnly = choices.some(
    (choice) => choice.provider === "openai" && choice.tts_models.length === 0,
  );
  const field = voiceField(speaker?.voices, chosen.tts_model);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setSaved(false);
    void run(async () => {
      apply(
        await api<Settings>("PUT", path, {
          ...chosen,
          paid_tier_confirmed: gemini && chosen.paid_tier_confirmed,
        }),
      );
      setSaved(true);
    });
  };

  return (
    <section>
      <h2>{t("voiceSettings")}</h2>
      <p className="muted">{t(localSpeaker ? "voiceSettingsTextBuiltIn" : "voiceSettingsText")}</p>
      <p className="muted">{t("voiceArabicBeta")}</p>
      {hears.length === 0 && <p>{t("voiceNoHearing")}</p>}
      {!localSpeaker && speaks.length === 0 && <p>{t("voiceNoSpeaking")}</p>}
      <form onSubmit={submit}>
        <Pick
          id="voice-stt-provider"
          label="voiceSttProvider"
          value={chosen.stt_provider}
          options={hears.map((choice) => choice.provider)}
          name={(provider) => t(`provider_${provider as Provider}`)}
          onChange={(provider) =>
            change({ stt_provider: provider as Provider | null, stt_model: null })
          }
        />
        <Pick
          id="voice-stt-model"
          label="voiceSttModel"
          value={chosen.stt_model}
          options={
            hears.find((choice) => choice.provider === chosen.stt_provider)?.stt_models ?? []
          }
          required={Boolean(chosen.stt_provider)}
          onChange={(model) => change({ stt_model: model })}
        />
        <Pick
          id="voice-tts-provider"
          label="voiceTtsProvider"
          value={chosen.tts_provider}
          options={speaks.map((choice) => choice.provider)}
          name={(provider) => t(`provider_${provider as Provider}`)}
          empty={localSpeaker ? t("voiceBuiltIn") : undefined}
          onChange={(provider) =>
            change({
              tts_provider: provider as Provider | null,
              tts_model: null,
              tts_voice: null,
            })
          }
        />
        {openaiListensOnly && <p className="muted">{t("voiceOpenaiListensOnly")}</p>}
        {localSpeaker && !chosen.tts_provider ? (
          <p className="muted">{t("voiceBuiltInText")}</p>
        ) : (
          <>
            <Pick
              id="voice-tts-model"
              label="voiceTtsModel"
              value={chosen.tts_model}
              options={speaker?.tts_models ?? []}
              required={Boolean(chosen.tts_provider)}
              onChange={(model) =>
                change({
                  tts_model: model,
                  tts_voice: keptVoice(speaker?.voices, model, chosen.tts_voice),
                })
              }
            />
            {field.how === "test" && <p>{t("error_voices_outdated")}</p>}
            {field.how === "type" && (
              <div className="field">
                <label htmlFor="voice-tts-voice">{t("voiceNameOptional")}</label>
                <input
                  id="voice-tts-voice"
                  dir="ltr"
                  maxLength={200}
                  aria-describedby="voice-tts-voice-hint"
                  value={chosen.tts_voice ?? ""}
                  onChange={(event) => change({ tts_voice: event.target.value || null })}
                />
                <p id="voice-tts-voice-hint" className="muted">
                  {t("voiceNameHint")}
                </p>
              </div>
            )}
            {field.how === "pick" && (
              <Pick
                id="voice-tts-voice"
                label="voiceName"
                // A saved voice of another model is not shown: it must be chosen again.
                value={keptVoice(speaker?.voices, chosen.tts_model, chosen.tts_voice)}
                options={field.voices}
                required={Boolean(chosen.tts_provider)}
                onChange={(voice) => change({ tts_voice: voice })}
              />
            )}
          </>
        )}
        {gemini && (
          <label className="check">
            <input
              type="checkbox"
              checked={chosen.paid_tier_confirmed}
              required
              onChange={(event) => change({ paid_tier_confirmed: event.target.checked })}
            />
            {t("chatGeminiConfirm")}
          </label>
        )}
        <ErrorText code={error} />
        <p role="status">{saved && t("saved")}</p>
        <button disabled={busy}>{t("voiceSave")}</button>
      </form>
    </section>
  );
}

function Pick({
  id,
  label,
  value,
  options,
  name,
  empty,
  required = false,
  onChange,
}: {
  id: string;
  label: Key;
  value: string | null;
  options: string[];
  /** Shown instead of the value. Without it the value is a technical name, always left to right. */
  name?: (option: string) => string;
  /** What choosing nothing means, when it means something. */
  empty?: string;
  required?: boolean;
  onChange: (value: string | null) => void;
}) {
  const { t } = useText();
  // A saved choice that is no longer offered stays visible until the admin changes it.
  const shown = value && !options.includes(value) ? [value, ...options] : options;
  return (
    <div className="field">
      <label htmlFor={id}>{t(label)}</label>
      <select
        id={id}
        value={value ?? ""}
        required={required}
        dir={name ? undefined : "ltr"}
        onChange={(event) => onChange(event.target.value || null)}
      >
        <option value="">{empty}</option>
        {shown.map((option) => (
          <option key={option} value={option}>
            {name ? name(option) : option}
          </option>
        ))}
      </select>
    </div>
  );
}
