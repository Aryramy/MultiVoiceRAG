"use client";

import { type FormEvent, useCallback, useEffect, useState } from "react";
import { ErrorText, useAction, useText } from "@/components/ui";
import { api, type OcrSettings as Settings, type Provider } from "@/lib/api";

/** The model that reads scanned pages. Choosing Gemini needs the admin to confirm a paid plan,
 * because Google may use free-tier content. The API refuses without it; this only asks. */
export function OcrSettings({ id }: { id: string }) {
  const { t } = useText();
  const { busy, error, run } = useAction();
  const [settings, setSettings] = useState<Settings | null>(null);
  const [provider, setProvider] = useState<Provider | "">("");
  const [model, setModel] = useState("");
  const [paid, setPaid] = useState(false);
  const [saved, setSaved] = useState(false);
  const path = `/workspaces/${id}/ocr`;

  const apply = (found: Settings) => {
    setSettings(found);
    setProvider(found.provider ?? "");
    setModel(found.model ?? "");
    setPaid(found.paid_tier_confirmed);
  };
  const load = useCallback(async () => apply(await api<Settings>("GET", path)), [path]);
  useEffect(() => {
    void run(load);
  }, [load, run]);

  const models = settings?.choices.find((choice) => choice.provider === provider)?.models ?? [];
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setSaved(false);
    void run(async () => {
      apply(await api<Settings>("PUT", path, { provider, model, paid_tier_confirmed: paid }));
      setSaved(true);
    });
  };

  return (
    <section>
      <h2>{t("ocrSettings")}</h2>
      <p className="muted">{t("ocrSettingsText")}</p>
      {settings && (
        <p className="muted">
          {t("ocrAllowance", {
            used: String(settings.month_used),
            reserved: String(settings.month_reserved),
            cap: String(settings.month_cap),
          })}
        </p>
      )}
      {settings && settings.choices.length === 0 && <p>{t("ocrNoChoices")}</p>}
      {settings && settings.choices.length > 0 && (
        <form onSubmit={submit}>
          <div className="field">
            <label htmlFor="ocr-provider">{t("ocrProvider")}</label>
            <select
              id="ocr-provider"
              value={provider}
              required
              onChange={(event) => {
                setProvider(event.target.value as Provider);
                setModel("");
                setPaid(false);
              }}
            >
              <option value="" />
              {settings.choices.map((choice) => (
                <option key={choice.provider} value={choice.provider}>
                  {t(`provider_${choice.provider}`)}
                </option>
              ))}
            </select>
          </div>
          <div className="field">
            <label htmlFor="ocr-model">{t("ocrModel")}</label>
            <select
              id="ocr-model"
              value={model}
              required
              dir="ltr"
              onChange={(event) => setModel(event.target.value)}
            >
              <option value="" />
              {models.map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
            </select>
          </div>
          {provider === "gemini" && (
            <label className="check">
              <input
                type="checkbox"
                checked={paid}
                required
                onChange={(event) => setPaid(event.target.checked)}
              />
              {t("ocrGeminiConfirm")}
            </label>
          )}
          <ErrorText code={error} />
          <p role="status">{saved && t("saved")}</p>
          <button disabled={busy}>{t("ocrSave")}</button>
        </form>
      )}
      {settings && settings.choices.length === 0 && <ErrorText code={error} />}
    </section>
  );
}
