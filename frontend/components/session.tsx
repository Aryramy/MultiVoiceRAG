"use client";

import { useRouter } from "next/navigation";
import { type ReactNode, useCallback, useEffect, useState } from "react";
import { TwoStepSetup, TwoStepVerify } from "@/components/two-step";
import { Card, ErrorText, Header, useAction, useText } from "@/components/ui";
import { api, ApiError, type Me } from "@/lib/api";

/** Shows its content only after sign-in is complete. The API enforces the same rule. */
export function SignedInPage({ children }: { children: (me: Me) => ReactNode }) {
  const { locale, t } = useText();
  const router = useRouter();
  const { busy, run } = useAction();
  const [me, setMe] = useState<Me | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setMe(await api<Me>("GET", "/auth/me"));
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 401) router.replace(`/${locale}/login`);
      else setError("unknown");
    }
  }, [locale, router]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- state changes after the request
    void load();
  }, [load]);

  if (!me) {
    return (
      <Card title={t("appName")}>{error ? <ErrorText code={error} /> : <p>{t("loading")}</p>}</Card>
    );
  }
  if (me.next_step === "verify") return <TwoStepVerify onDone={load} />;
  if (me.next_step === "setup") return <TwoStepSetup onDone={load} />;
  return (
    <>
      <Header>
        <bdi className="muted">{me.email}</bdi>
        <button
          className="link"
          disabled={busy}
          onClick={() =>
            run(async () => {
              await api("POST", "/auth/logout");
              router.replace(`/${locale}/login`);
            })
          }
        >
          {t("signOut")}
        </button>
      </Header>
      <main>{children(me)}</main>
    </>
  );
}
