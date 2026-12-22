"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { ChatSettings } from "@/components/chat-settings";
import { ProviderSettings } from "@/components/providers";
import { SignedInPage } from "@/components/session";
import { ErrorText, Field, Form, useAction, useText } from "@/components/ui";
import { VoiceSettings } from "@/components/voice-settings";
import { api, ApiError, type Role, roles } from "@/lib/api";

type Workspace = { id: string; name: string; role: Role };
type Member = { id: string; email: string; role: Role; is_you: boolean };
type Invitation = { id: string; email: string; role: Role };

export default function WorkspacePage() {
  const { id } = useParams<{ id: string }>();
  return <SignedInPage>{() => <WorkspaceView key={id} id={id} />}</SignedInPage>;
}

function WorkspaceView({ id }: { id: string }) {
  const { locale, t } = useText();
  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api<Workspace>("GET", `/workspaces/${encodeURIComponent(id)}`)
      .then(setWorkspace)
      .catch((caught) => setError(caught instanceof ApiError ? caught.code : "unknown"));
  }, [id]);
  if (!workspace) return error ? <ErrorText code={error} /> : <p>{t("loading")}</p>;
  return (
    <>
      <section>
        <h1>
          <bdi>{workspace.name}</bdi>
        </h1>
        <p className="muted">{t("yourRole", { role: t(`role_${workspace.role}`) })}</p>
        <p>
          <Link href={`/${locale}/workspaces/${workspace.id}/chat`}>{t("openChat")}</Link>
        </p>
      </section>
      {workspace.role === "admin" && (
        <>
          <section>
            <Link href={`/${locale}/workspaces/${workspace.id}/documents`}>
              {t("openDocuments")}
            </Link>
          </section>
          <ProviderSettings id={workspace.id} />
          <ChatSettings id={workspace.id} />
          <VoiceSettings id={workspace.id} />
          <People id={workspace.id} />
        </>
      )}
    </>
  );
}

function People({ id }: { id: string }) {
  const { t } = useText();
  const { busy, error, run } = useAction();
  const [members, setMembers] = useState<Member[]>([]);
  const [invitations, setInvitations] = useState<Invitation[]>([]);
  const [sentTo, setSentTo] = useState<string | null>(null);
  const base = `/workspaces/${id}`;

  const load = useCallback(async () => {
    const [people, pending] = await Promise.all([
      api<Member[]>("GET", `${base}/members`),
      api<Invitation[]>("GET", `${base}/invitations`),
    ]);
    setMembers(people);
    setInvitations(pending);
  }, [base]);
  useEffect(() => {
    void run(load);
  }, [load, run]);

  const change = (method: string, path: string, body?: unknown) =>
    run(async () => {
      await api(method, base + path, body);
      await load();
    });

  return (
    <>
      <section>
        <h2>{t("members")}</h2>
        <ErrorText code={error} />
        <ul className="list">
          {members.map((member) => (
            <li key={member.id}>
              <span>
                <bdi>{member.email}</bdi> {member.is_you && `(${t("you")})`}
              </span>
              <span className="actions">
                <select
                  aria-label={t("roleFor", { email: member.email })}
                  value={member.role}
                  disabled={busy}
                  onChange={(event) =>
                    change("PATCH", `/members/${member.id}`, { role: event.target.value })
                  }
                >
                  <RoleOptions />
                </select>
                <button
                  className="link danger"
                  disabled={busy}
                  onClick={() => {
                    if (window.confirm(t("confirmRemove", { email: member.email }))) {
                      void change("DELETE", `/members/${member.id}`);
                    }
                  }}
                >
                  {t("remove")}
                </button>
              </span>
            </li>
          ))}
        </ul>
      </section>
      <section>
        <h2>{t("invite")}</h2>
        <Form
          action={t("invite")}
          onSubmit={async ({ email, role }, form) => {
            setSentTo(null);
            await api("POST", `${base}/invitations`, { email, role });
            form.reset();
            setSentTo(email);
            await load();
          }}
        >
          <Field name="email" label={t("email")} type="email" autoComplete="off" />
          <div className="field">
            <label htmlFor="invite-role">{t("role")}</label>
            <select id="invite-role" name="role" defaultValue="client">
              <RoleOptions />
            </select>
          </div>
        </Form>
        <p role="status">{sentTo && t("invited", { email: sentTo })}</p>
      </section>
      <section>
        <h2>{t("invitations")}</h2>
        {invitations.length === 0 && <p className="muted">{t("noInvitations")}</p>}
        <ul className="list">
          {invitations.map((invitation) => (
            <li key={invitation.id}>
              <span>
                <bdi>{invitation.email}</bdi>{" "}
                <span className="muted">{t(`role_${invitation.role}`)}</span>
              </span>
              <button
                className="link danger"
                disabled={busy}
                onClick={() => change("DELETE", `/invitations/${invitation.id}`)}
              >
                {t("cancel")}
              </button>
            </li>
          ))}
        </ul>
      </section>
    </>
  );
}

function RoleOptions() {
  const { t } = useText();
  return roles.map((role) => (
    <option key={role} value={role}>
      {t(`role_${role}`)}
    </option>
  ));
}
