"use client";

import { type FormEvent, useCallback, useEffect, useState } from "react";
import { ErrorText, Field, Form, useAction, useText } from "@/components/ui";
import { api, type Role, roles } from "@/lib/api";

type Member = {
  id: string;
  email: string;
  role: Role;
  is_you: boolean;
  /** Empty: the workspace's default. */
  daily_question_quota: number | null;
};
type Invitation = { id: string; email: string; role: Role };

export function People({ id }: { id: string }) {
  const { t } = useText();
  const { busy, error, run } = useAction();
  const [members, setMembers] = useState<Member[]>([]);
  const [invitations, setInvitations] = useState<Invitation[]>([]);
  const [sentTo, setSentTo] = useState<string | null>(null);
  const [savedFor, setSavedFor] = useState<string | null>(null);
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

  const change = (method: string, path: string, body?: unknown) => {
    setSavedFor(null);
    return run(async () => {
      await api(method, base + path, body);
      await load();
    });
  };
  const saveQuota = (event: FormEvent<HTMLFormElement>, member: Member) => {
    event.preventDefault();
    const value = String(new FormData(event.currentTarget).get("quota") ?? "").trim();
    setSavedFor(null);
    void run(async () => {
      await api("PUT", `${base}/chat/quotas/${member.id}`, {
        daily_question_quota: value === "" ? null : Number(value),
      });
      await load();
      setSavedFor(member.id);
    });
  };

  return (
    <>
      <section>
        <h2>{t("members")}</h2>
        <p className="muted">{t("quotaHint")}</p>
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
              <form className="quota" onSubmit={(event) => saveQuota(event, member)}>
                <label>
                  {t("personalQuota")}
                  <input
                    name="quota"
                    type="number"
                    min={0}
                    max={100000}
                    step={1}
                    dir="ltr"
                    aria-label={t("quotaFor", { email: member.email })}
                    defaultValue={member.daily_question_quota ?? ""}
                    placeholder={t("quotaDefault")}
                  />
                </label>
                <button className="quiet" disabled={busy}>
                  {t("save")}
                </button>
                <span role="status">{savedFor === member.id && t("saved")}</span>
              </form>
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
