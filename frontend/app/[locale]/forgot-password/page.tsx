"use client";

import Link from "next/link";
import { useState } from "react";
import { Card, Field, Form, useText } from "@/components/ui";
import { api } from "@/lib/api";

export default function ForgotPasswordPage() {
  const { locale, t } = useText();
  const [sent, setSent] = useState(false);
  return (
    <Card title={t("forgotTitle")}>
      {sent ? (
        <p role="status">{t("linkSent")}</p>
      ) : (
        <>
          <p>{t("forgotText")}</p>
          <Form
            action={t("sendLink")}
            onSubmit={async ({ email }) => {
              await api("POST", "/auth/forgot-password", { email });
              setSent(true);
            }}
          >
            <Field name="email" label={t("email")} type="email" autoComplete="username" />
          </Form>
        </>
      )}
      <p>
        <Link href={`/${locale}/login`}>{t("backToSignIn")}</Link>
      </p>
    </Card>
  );
}
