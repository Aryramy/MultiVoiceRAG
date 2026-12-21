"use client";

import { type FormEvent, useCallback, useEffect, useState } from "react";
import { ErrorText, useAction, useText } from "@/components/ui";
import { api, type ChatSettings as Settings, type Provider } from "@/lib/api";

/** The model that writes answers, how long conversations are kept and the daily question limit.
 * Choosing Gemini needs the admin to confirm a paid plan. The API checks all of it. */
export function ChatSettings({ id }: { id: string }) {
  const { t } = useText();
  const { busy, error, run } = useAction();
  const [settings, setSettings] = useState<Settings | null>(null);
  const [provider, setProvider] = useState<Provider | "">("");
  const [model, setModel] = useState("");
  const [paid, setPaid] = useState(false);
  const [days, setDays] = useState(90);
  const [quota, setQuota] = useState(200);
  const [saved, setSaved] = useState(false);
  const path = `/workspaces/${id}/chat/settings`;

  const apply = (found: Settings) => {
    setSettings(found);
    setProvider(found.provider ?? "");
    setModel(found.model ?? "");
    setPaid(found.paid_tier_confirmed);
    setDays(found.retention_days);
    setQuota(found.daily_question_quota);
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
      apply(
        await api<Settings>("PUT", path, {
          provider: provider || null,
          model: provider ? model : null,
          paid_tier_confirmed: paid,
          retention_days: days,
          daily_question_quota: quota,
        }),
      );
      setSaved(true);
    });
  };

  return (
    <section>
      <h2>{t("chatSettings")}</h2>
      <p className="muted">{t("chatSettingsText")}</p>
      {settings && settings.choices.length === 0 && <p>{t("chatNoChoices")}</p>}
      {settings && (
        <form onSubmit={submit}>
          {settings.choices.length > 0 && (
            <>
              <div className="field">
                <label htmlFor="chat-provider">{t("ocrProvider")}</label>
                <select
                  id="chat-provider"
                  value={provider}
                  onChange={(event) => {
                    setProvider(event.target.value as Provider | "");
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
                <label htmlFor="chat-model">{t("ocrModel")}</label>
                <select
                  id="chat-model"
                  value={model}
                  required={Boolean(provider)}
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
                  {t("chatGeminiConfirm")}
                </label>
              )}
            </>
          )}
          <div className="field">
            <label htmlFor="chat-days">{t("retentionDays")}</label>
            <input
              id="chat-days"
              type="number"
              min={1}
              max={3650}
              required
              value={days}
              onChange={(event) => setDays(Number(event.target.value))}
            />
          </div>
          <div className="field">
            <label htmlFor="chat-quota">{t("dailyQuota")}</label>
            <input
              id="chat-quota"
              type="number"
              min={0}
              max={100000}
              required
              value={quota}
              onChange={(event) => setQuota(Number(event.target.value))}
            />
          </div>
          <ErrorText code={error} />
          <p role="status">{saved && t("saved")}</p>
          <button disabled={busy}>{t("chatSave")}</button>
        </form>
      )}
      {!settings && <ErrorText code={error} />}
    </section>
  );
}
