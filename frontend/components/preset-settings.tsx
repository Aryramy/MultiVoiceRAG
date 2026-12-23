"use client";

import { type FormEvent, useCallback, useEffect, useState } from "react";
import { ErrorText, useAction, useText } from "@/components/ui";
import { api, type Preset } from "@/lib/api";
import { direction, locales } from "@/lib/i18n";

const STARTERS = 4;

/** What members see around the chat, in both languages, and strict grounding. */
export function PresetSettings({ id }: { id: string }) {
  const { t } = useText();
  const { busy, error, run } = useAction();
  const [preset, setPreset] = useState<Preset | null>(null);
  const [saved, setSaved] = useState(false);
  const path = `/workspaces/${id}/preset`;
  const load = useCallback(async () => setPreset(await api<Preset>("GET", path)), [path]);
  useEffect(() => {
    void run(load);
  }, [load, run]);

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const text = (name: string) => String(form.get(name) ?? "");
    const starters = (locale: string) =>
      form.getAll(`starters_${locale}`).map(String).filter((starter) => starter.trim());
    setSaved(false);
    void run(async () => {
      setPreset(
        await api<Preset>("PUT", path, {
          name_en: text("name_en"),
          name_ar: text("name_ar"),
          welcome_en: text("welcome_en"),
          welcome_ar: text("welcome_ar"),
          disclaimer_en: text("disclaimer_en"),
          disclaimer_ar: text("disclaimer_ar"),
          starters_en: starters("en"),
          starters_ar: starters("ar"),
          strict: form.get("strict") !== null,
        }),
      );
      setSaved(true);
    });
  };

  return (
    <section>
      <h2>{t("assistant")}</h2>
      <p className="muted">{t("presetText")}</p>
      {preset && (
        <form onSubmit={submit}>
          {locales.map((locale) => (
            <fieldset key={locale}>
              <legend>{t(`presetTexts_${locale}`)}</legend>
              <div className="field">
                <label htmlFor={`name_${locale}`}>{t("presetName")}</label>
                <input
                  id={`name_${locale}`}
                  name={`name_${locale}`}
                  lang={locale}
                  dir={direction(locale)}
                  maxLength={60}
                  defaultValue={preset[`name_${locale}`]}
                />
              </div>
              <div className="field">
                <label htmlFor={`welcome_${locale}`}>{t("presetWelcome")}</label>
                <textarea
                  id={`welcome_${locale}`}
                  name={`welcome_${locale}`}
                  lang={locale}
                  dir={direction(locale)}
                  maxLength={300}
                  defaultValue={preset[`welcome_${locale}`]}
                />
              </div>
              <div className="field">
                <label htmlFor={`disclaimer_${locale}`}>{t("presetDisclaimer")}</label>
                <textarea
                  id={`disclaimer_${locale}`}
                  name={`disclaimer_${locale}`}
                  lang={locale}
                  dir={direction(locale)}
                  maxLength={500}
                  defaultValue={preset[`disclaimer_${locale}`]}
                />
              </div>
              {Array.from({ length: STARTERS }, (_, index) => (
                <div className="field" key={index}>
                  <label htmlFor={`starter_${locale}_${index}`}>
                    {t("presetStarter", { number: String(index + 1) })}
                  </label>
                  <input
                    id={`starter_${locale}_${index}`}
                    name={`starters_${locale}`}
                    lang={locale}
                    dir={direction(locale)}
                    maxLength={200}
                    defaultValue={preset[`starters_${locale}`][index] ?? ""}
                  />
                </div>
              ))}
            </fieldset>
          ))}
          <label className="check">
            <input
              type="checkbox"
              name="strict"
              defaultChecked={preset.strict}
              // A preset that is already strict can still be switched off.
              disabled={!preset.strict_available && !preset.strict}
            />
            {t("presetStrict")}
          </label>
          <p className="muted">
            {t(preset.strict_available ? "presetStrictHint" : "presetStrictMissing")}
          </p>
          <ErrorText code={error} />
          <p role="status">{saved && t("saved")}</p>
          <button disabled={busy}>{t("presetSave")}</button>
        </form>
      )}
      {!preset && <ErrorText code={error} />}
    </section>
  );
}
