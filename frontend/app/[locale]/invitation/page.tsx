"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Card, ErrorText, Field, Form, useText } from "@/components/ui";
import { api, ApiError, type Me, type Role } from "@/lib/api";

type Invitation = { email: string; role: Role; workspace: string };

export default function InvitationPage() {
  const { locale, t } = useText();
  const router = useRouter();
  const [token, setToken] = useState("");
  const [invitation, setInvitation] = useState<Invitation | null>(null);
  const [signedIn, setSignedIn] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const value = window.location.hash.slice(1) || "missing";
    const load = async () => {
      try {
        const found = await api<Invitation>("POST", "/auth/invitation", { token: value });
        const me = await api<Me>("GET", "/auth/me").catch(() => null);
        setSignedIn(me?.next_step === null && me.email.toLowerCase() === found.email);
        setToken(value);
        setInvitation(found);
      } catch (caught) {
        setError(caught instanceof ApiError ? caught.code : "unknown");
      }
    };
    void load();
  }, []);

  if (!invitation) {
    return (
      <Card title={t("appName")}>{error ? <ErrorText code={error} /> : <p>{t("loading")}</p>}</Card>
    );
  }
  const { email, role, workspace } = invitation;
  return (
    <Card title={t("invitationTitle", { workspace })}>
      <p>{t("invitationText", { role: t(`role_${role}`), email })}</p>
      <Form
        action={t(signedIn ? "joinExisting" : "join")}
        onSubmit={async ({ password }) => {
          await api("POST", "/auth/invitation/accept", { token, password });
          router.replace(`/${locale}`);
        }}
      >
        {!signedIn && (
          <Field
            name="password"
            label={t("newPassword")}
            type="password"
            autoComplete="new-password"
            hint={t("passwordHint")}
            maxLength={128}
          />
        )}
      </Form>
      {!signedIn && (
        <p>
          <Link href={`/${locale}/login`}>{t("signIn")}</Link>
        </p>
      )}
    </Card>
  );
}
