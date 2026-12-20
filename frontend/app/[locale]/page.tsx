"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { SignedInPage } from "@/components/session";
import { Field, Form, useText } from "@/components/ui";
import { api, type Me } from "@/lib/api";

export default function HomePage() {
  return <SignedInPage>{(me) => <Home me={me} />}</SignedInPage>;
}

function Home({ me }: { me: Me }) {
  const { locale, t } = useText();
  return (
    <>
      {me.operator && <Operator />}
      {(!me.operator || me.workspaces.length > 0) && (
        <section>
          <h1>{t("workspaces")}</h1>
          {me.workspaces.length === 0 && <p>{t("noWorkspaces")}</p>}
          <ul className="list">
            {me.workspaces.map((workspace) => (
              <li key={workspace.id}>
                <Link href={`/${locale}/workspaces/${workspace.id}`}>
                  <bdi>{workspace.name}</bdi>
                </Link>
                <span className="muted">{t(`role_${workspace.role}`)}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}

function Operator() {
  const { t } = useText();
  const [workspaces, setWorkspaces] = useState<{ id: string; name: string }[]>([]);
  const [sentTo, setSentTo] = useState<string | null>(null);
  const load = useCallback(async () => {
    setWorkspaces(await api("GET", "/operator/workspaces"));
  }, []);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- state changes after the request
    load().catch(() => undefined);
  }, [load]);
  return (
    <>
      <section>
        <h1>{t("operatorTitle")}</h1>
        <ul className="list">
          {workspaces.map((workspace) => (
            <li key={workspace.id}>
              <bdi>{workspace.name}</bdi>
            </li>
          ))}
        </ul>
      </section>
      <section>
        <h2>{t("newWorkspace")}</h2>
        <Form
          action={t("create")}
          onSubmit={async ({ name, admin_email }, form) => {
            setSentTo(null);
            await api("POST", "/operator/workspaces", { name, admin_email });
            form.reset();
            setSentTo(admin_email);
            await load();
          }}
        >
          <Field name="name" label={t("workspaceName")} maxLength={120} autoComplete="off" />
          <Field name="admin_email" label={t("adminEmail")} type="email" autoComplete="off" />
        </Form>
        <p role="status">{sentTo && t("invited", { email: sentTo })}</p>
      </section>
    </>
  );
}
