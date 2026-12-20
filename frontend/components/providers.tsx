"use client";

import { useCallback, useEffect, useState } from "react";
import { ErrorText, Field, Form, useAction, useText } from "@/components/ui";
import { api, type Capability, type ProviderKey, type Providers, type Provider } from "@/lib/api";

/** Key settings of one workspace. Only admins see it; the API enforces that. */
export function ProviderSettings({ id }: { id: string }) {
  const { t } = useText();
  const { busy, error, run } = useAction();
  const [data, setData] = useState<Providers | null>(null);
  const base = `/workspaces/${id}/providers`;

  const load = useCallback(async () => {
    setData(await api<Providers>("GET", base));
  }, [base]);
  useEffect(() => {
    void run(load);
  }, [load, run]);

  if (!data) return <ErrorText code={error} />;
  const { features, keys, allowed } = data;
  const missing = (["llm", "stt", "tts"] as const).filter((c) => !features[c]);
  // A saved key stays listed after its provider is blocked, so it can be removed.
  const shown = [...new Set([...allowed, ...keys.map((key) => key.provider)])];

  return (
    <section>
      <h2>{t("providers")}</h2>
      <p className="muted">{t("providersText")}</p>
      <ul className="list features">
        <li>
          <span>{t("featureChat")}</span>
          <span>{features.chat ? t("ready") : t("needs", { what: t("capability_llm") })}</span>
        </li>
        <li>
          <span>{t("featureVoice")}</span>
          <span>
            {features.voice
              ? t("ready")
              : t("needs", {
                  what: missing.map((c) => t(`capability_${c}`)).join(t("listSeparator")),
                })}
          </span>
        </li>
      </ul>
      <ErrorText code={error} />
      {allowed.length === 0 && <p>{t("noProviders")}</p>}
      {shown.map((provider) => (
        <ProviderCard
          key={provider}
          provider={provider}
          saved={keys.find((key) => key.provider === provider)}
          allowed={allowed.includes(provider)}
          busy={busy}
          base={base}
          reload={load}
          act={(method, path) =>
            run(async () => {
              await api(method, base + path);
              await load();
            })
          }
        />
      ))}
    </section>
  );
}

function ProviderCard({
  provider,
  saved,
  allowed,
  busy,
  base,
  reload,
  act,
}: {
  provider: Provider;
  saved: ProviderKey | undefined;
  allowed: boolean;
  busy: boolean;
  base: string;
  reload: () => Promise<void>;
  act: (method: string, path: string) => Promise<void>;
}) {
  const { locale, t } = useText();
  const [open, setOpen] = useState(false);
  const [done, setDone] = useState(false);
  const name = t(`provider_${provider}`);
  const names = (capabilities: Capability[]) =>
    capabilities.map((c) => t(`capability_${c}`)).join(t("listSeparator"));

  return (
    <article className="provider" aria-label={name}>
      <h3>{name}</h3>
      {!saved && <p className="muted">{t("noKey")}</p>}
      {saved && (
        <>
          <p>
            {t("savedKey")} <bdi dir="ltr">{saved.masked_key}</bdi>
            {saved.endpoint && (
              <>
                <br />
                <bdi dir="ltr">{saved.endpoint}</bdi>
              </>
            )}
          </p>
          {!saved.allowed && <p className="error">{t("error_provider_not_allowed")}</p>}
          {saved.error ? (
            <ErrorText code={saved.error} />
          ) : (
            <p>{t("canDo", { what: names(saved.capabilities) || t("nothing") })}</p>
          )}
          <p className="muted">
            {t("checkedAt", {
              time: new Date(saved.checked_at).toLocaleString(locale),
            })}
          </p>
          <details>
            <summary>
              {t("modelsAndVoices", {
                models: String(saved.models.length),
                voices: String(saved.voices.length),
              })}
            </summary>
            <p className="muted">{t("detected")}</p>
            <ul className="list scroll">
              {saved.models.map((model) => (
                <li key={model.id}>
                  <bdi dir="ltr">{model.id}</bdi>
                  <span className="muted">{names(model.capabilities)}</span>
                </li>
              ))}
            </ul>
            {saved.voices.length > 0 && (
              <p className="scroll">
                {t("voices")} <bdi dir="ltr">{saved.voices.join(", ")}</bdi>
              </p>
            )}
          </details>
          <p className="actions">
            {allowed && (
              <button
                className="link"
                disabled={busy}
                onClick={() => act("POST", `/${provider}/test`)}
              >
                {t("testAgain")}
              </button>
            )}
            <button
              className="link danger"
              disabled={busy}
              onClick={() => {
                if (window.confirm(t("confirmRemoveKey", { provider: name }))) {
                  setDone(false);
                  void act("DELETE", `/${provider}`);
                }
              }}
            >
              {t("removeKey")}
            </button>
          </p>
        </>
      )}
      {allowed && (
        <details open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
          <summary>{saved ? t("replaceKey") : t("addKey")}</summary>
          <Form
            action={t("testAndSave")}
            onSubmit={async ({ api_key, endpoint }, form) => {
              setDone(false);
              await api("PUT", `${base}/${provider}`, { api_key, endpoint });
              form.reset();
              setOpen(false);
              setDone(true);
              await reload();
            }}
          >
            {provider === "compatible" && (
              <Field
                name="endpoint"
                label={t("endpoint")}
                hint={t("endpointHint")}
                type="url"
                autoComplete="off"
                maxLength={500}
                code
              />
            )}
            <Field
              name="api_key"
              label={t("apiKey")}
              type="password"
              // Stops the browser filling in a saved sign-in password.
              autoComplete="new-password"
              maxLength={500}
            />
          </Form>
        </details>
      )}
      <p role="status">{done && t("keySaved")}</p>
    </article>
  );
}
