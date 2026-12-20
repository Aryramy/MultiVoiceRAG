"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { Card, Field, Form, useText } from "@/components/ui";
import { api } from "@/lib/api";

export default function LoginPage() {
  const { locale, t } = useText();
  const router = useRouter();
  return (
    <Card title={t("signIn")}>
      <Form
        action={t("signIn")}
        onSubmit={async ({ email, password }) => {
          await api("POST", "/auth/login", { email, password });
          router.replace(`/${locale}`);
        }}
      >
        <Field name="email" label={t("email")} type="email" autoComplete="username" />
        <Field
          name="password"
          label={t("password")}
          type="password"
          autoComplete="current-password"
        />
      </Form>
      <p>
        <Link href={`/${locale}/forgot-password`}>{t("forgot")}</Link>
      </p>
    </Card>
  );
}
