"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { SignedInPage } from "@/components/session";
import { Field, Form, useText } from "@/components/ui";
import { api, type Me, type Provider, providers } from "@/lib/api";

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

type OperatorWorkspace = {
  id: string;
  name: string;
  allowed_providers: Provider[] | null;
  strict_local_only: boolean;
  ocr_pages_per_month: number;
  page_limit: number;
  member_limit: number;
};

function Limits({
  workspace,
  reload,
}: {
  workspace: OperatorWorkspace;
  reload: () => Promise<void>;
}) {
  const { t } = useText();
  const [done, setDone] = useState(false);
  return (
    <details>
      <summary>{t("workspaceLimits")}</summary>
      <Form
        action={t("save")}
        onSubmit={async (values) => {
          setDone(false);
          await api("PATCH", `/operator/workspaces/${workspace.id}`, {
            strict_local_only: "strict_local_only" in values,
            ocr_pages_per_month: Number(values.ocr_pages_per_month),
            page_limit: Number(values.page_limit),
            member_limit: Number(values.member_limit),
          });
          await reload();
          setDone(true);
        }}
      >
        <label className="check">
          <input
            type="checkbox"
            name="strict_local_only"
            defaultChecked={workspace.strict_local_only}
          />
          {t("strictLocalOnly")}
        </label>
        <p className="muted">{t("strictLocalOnlyHint")}</p>
        <Field
          name="ocr_pages_per_month"
          label={t("ocrPagesPerMonth")}
          type="number"
          min={0}
          max={1000000}
          step={1}
          defaultValue={workspace.ocr_pages_per_month}
          code
        />
        <Field
          name="page_limit"
          label={t("pageLimit")}
          type="number"
          min={0}
          max={1000000}
          step={1}
          defaultValue={workspace.page_limit}
          code
        />
        <Field
          name="member_limit"
          label={t("memberLimit")}
          type="number"
          min={1}
          max={10000}
          step={1}
          defaultValue={workspace.member_limit}
          code
        />
        <p className="muted">{t("limitsHint")}</p>
      </Form>
      <p role="status">{done && t("saved")}</p>
    </details>
  );
}

function Allowed({
  workspace,
  reload,
}: {
  workspace: OperatorWorkspace;
  reload: () => Promise<void>;
}) {
  const { t } = useText();
  const [done, setDone] = useState(false);
  return (
    <details>
      <summary>{t("allowedProviders")}</summary>
      <p className="muted">{t("allowedText")}</p>
      <Form
        action={t("save")}
        onSubmit={async (values) => {
          setDone(false);
          const chosen = providers.filter((provider) => provider in values);
          // Everything ticked is stored as "no limit".
          await api("PUT", `/operator/workspaces/${workspace.id}/providers`, {
            allowed: chosen.length === providers.length ? null : chosen,
          });
          await reload();
          setDone(true);
        }}
      >
        {providers.map((provider) => (
          <label key={provider} className="check">
            <input
              type="checkbox"
              name={provider}
              defaultChecked={workspace.allowed_providers?.includes(provider) ?? true}
            />
            {t(`provider_${provider}`)}
          </label>
        ))}
      </Form>
      <p role="status">{done && t("saved")}</p>
    </details>
  );
}

function Operator() {
  const { t } = useText();
  const [workspaces, setWorkspaces] = useState<OperatorWorkspace[]>([]);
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
              <Allowed workspace={workspace} reload={load} />
              <Limits workspace={workspace} reload={load} />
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
