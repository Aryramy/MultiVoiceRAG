"use client";

import { QRCodeSVG } from "qrcode.react";
import { useState } from "react";
import { Card, ErrorText, Field, Form, useAction, useText } from "@/components/ui";
import { api } from "@/lib/api";

export function TwoStepVerify({ onDone }: { onDone: () => void }) {
  const { t } = useText();
  return (
    <Card title={t("verifyTitle")}>
      <p>{t("verifyText")}</p>
      <Form
        action={t("confirm")}
        onSubmit={async ({ code }) => {
          await api("POST", "/auth/two-step/verify", { code });
          onDone();
        }}
      >
        <Field name="code" label={t("code")} code autoComplete="one-time-code" minLength={6} />
      </Form>
    </Card>
  );
}

export function TwoStepSetup({ onDone }: { onDone: () => void }) {
  const { t } = useText();
  const { busy, error, run } = useAction();
  const [setup, setSetup] = useState<{ secret: string; uri: string } | null>(null);
  const [codes, setCodes] = useState<string[] | null>(null);

  if (codes) {
    return (
      <Card title={t("recoveryTitle")}>
        <p>{t("recoveryText")}</p>
        <ul className="codes" dir="ltr">
          {codes.map((code) => (
            <li key={code}>{code}</li>
          ))}
        </ul>
        <button onClick={onDone}>{t("recoverySaved")}</button>
      </Card>
    );
  }
  if (!setup) {
    return (
      <Card title={t("setupTitle")}>
        <p>{t("setupText")}</p>
        <ErrorText code={error} />
        <button
          disabled={busy}
          onClick={() => run(async () => setSetup(await api("POST", "/auth/two-step/setup")))}
        >
          {t("setupTitle")}
        </button>
      </Card>
    );
  }
  return (
    <Card title={t("setupTitle")}>
      <p>{t("setupText")}</p>
      <div className="qr">
        <QRCodeSVG value={setup.uri} size={184} marginSize={2} title={t("setupTitle")} />
      </div>
      <p>
        {t("setupManual")} <code dir="ltr">{setup.secret}</code>
      </p>
      <Form
        action={t("confirm")}
        onSubmit={async ({ code }) => {
          const answer = await api<{ recovery_codes: string[] }>("POST", "/auth/two-step/enable", {
            code,
          });
          setCodes(answer.recovery_codes);
        }}
      >
        <Field name="code" label={t("code")} code autoComplete="one-time-code" minLength={6} />
      </Form>
    </Card>
  );
}
