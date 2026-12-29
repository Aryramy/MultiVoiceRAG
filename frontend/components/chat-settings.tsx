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
  // "provider/model", or empty for none.
  const [check, setCheck] = useState("");
  const [checkPaid, setCheckPaid] = useState(false);
  const [days, setDays] = useState(90);
  const [quota, setQuota] = useState(200);
  const [saved, setSaved] = useState(false);
  const path = `/workspaces/${id}/chat/settings`;

  const apply = (found: Settings) => {
    setSettings(found);
    setProvider(found.provider ?? "");
    setModel(found.model ?? "");
    setPaid(found.paid_tier_confirmed);
    setCheck(found.check_provider ? `${found.check_provider}/${found.check_model}` : "");
    setCheckPaid(found.check_paid_tier_confirmed);
    setDays(found.retention_days);
    setQuota(found.daily_question_quota);
  };
  const load = useCallback(async () => apply(await api<Settings>("GET", path)), [path]);
  useEffect(() => {
    void run(load);
  }, [load, run]);

  const models = settings?.choices.find((choice) => choice.provider === provider)?.models ?? [];
  const strict = settings?.verification_mode === "strict";
  // The field is hidden in standard mode, so a choice that is no longer allowed is dropped there:
  // the admin could not see what to change.
  const allowed = settings?.check_choices.some((choice) =>
    choice.models.some((name) => check === `${choice.provider}/${name}`),
  );
  const sent = strict || allowed ? check : "";
  const slash = sent.indexOf("/");
  const checkProvider = sent ? (sent.slice(0, slash) as Provider) : null;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setSaved(false);
    void run(async () => {
      apply(
        await api<Settings>("PUT", path, {
          provider: provider || null,
          model: provider ? model : null,
          paid_tier_confirmed: paid,
          check_provider: checkProvider,
          check_model: sent ? sent.slice(slash + 1) : null,
          check_paid_tier_confirmed: Boolean(sent) && checkPaid,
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
          {!strict && <p className="muted">{t("standardText")}</p>}
          {strict && settings.check_choices.length === 0 && <p>{t("checkNoChoices")}</p>}
          {strict && (settings.check_choices.length > 0 || check) && (
            <>
              <div className="field">
                <label htmlFor="chat-check">{t("checkModel")}</label>
                <select
                  id="chat-check"
                  value={check}
                  aria-describedby="chat-check-text"
                  onChange={(event) => {
                    setCheck(event.target.value);
                    setCheckPaid(false);
                  }}
                >
                  <option value="">{t("checkNone")}</option>
                  {settings.check_choices.flatMap((choice) =>
                    choice.models.map((name) => (
                      <option key={name} value={`${choice.provider}/${name}`}>
                        {`${t(`provider_${choice.provider}`)}: ${name}`}
                      </option>
                    )),
                  )}
                </select>
                <p id="chat-check-text" className="muted">
                  {t("checkText")}
                </p>
              </div>
              {checkProvider === "gemini" && (
                <label className="check">
                  <input
                    type="checkbox"
                    checked={checkPaid}
                    required
                    onChange={(event) => setCheckPaid(event.target.checked)}
                  />
                  {t("checkGeminiConfirm")}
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
