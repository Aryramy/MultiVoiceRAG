"use client";

import Link from "next/link";
import { useState } from "react";
import { Card, Field, Form, useText } from "@/components/ui";
import { api } from "@/lib/api";

export default function ResetPasswordPage() {
  const { locale, t } = useText();
  const [saved, setSaved] = useState(false);
  return (
    <Card title={t("resetTitle")}>
      {saved ? (
        <p role="status">{t("passwordSaved")}</p>
      ) : (
        <Form
          action={t("savePassword")}
          onSubmit={async ({ password }) => {
            const token = window.location.hash.slice(1) || "missing";
            await api("POST", "/auth/reset-password", { token, password });
            window.history.replaceState(null, "", window.location.pathname);
            setSaved(true);
          }}
        >
          <Field
            name="password"
            label={t("newPassword")}
            type="password"
            autoComplete="new-password"
            hint={t("passwordHint")}
            maxLength={128}
          />
        </Form>
      )}
      <p>
        <Link href={`/${locale}/login`}>{t("backToSignIn")}</Link>
      </p>
    </Card>
  );
}
