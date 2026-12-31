"use client";

import { useCallback, useEffect, useState } from "react";
import { UnderstoodAs } from "@/components/chat";
import { ErrorText, useAction, useText } from "@/components/ui";
import {
  api,
  type AuditEntry,
  type AuditPage,
  type Provider,
  providers,
  type Report,
  type Usage,
} from "@/lib/api";
import { auditKey } from "@/lib/i18n";
import { byDocument } from "@/lib/source-list";

/** Counts only: questions and answers are never shown here. */
export function UsageView({ id }: { id: string }) {
  const { t } = useText();
  const { error, run } = useAction();
  const [usage, setUsage] = useState<Usage | null>(null);
  const load = useCallback(
    async () => setUsage(await api<Usage>("GET", `/workspaces/${id}/usage`)),
    [id],
  );
  useEffect(() => {
    void run(load);
  }, [load, run]);
  if (!usage) return <ErrorText code={error} />;
  const days = String(usage.days);
  const of = (used: number, limit: number) =>
    t("usedOf", { used: String(used), limit: String(limit) });
  const name = (provider: string) =>
    providers.includes(provider as Provider) ? t(`provider_${provider as Provider}`) : provider;
  return (
    <>
      <section>
        <h2>{t("usage")}</h2>
        <p className="muted">{t("usageText")}</p>
        <dl className="facts">
          <dt>{t("questionsToday")}</dt>
          <dd>{usage.questions_today}</dd>
          <dt>{t("questionsPeriod", { days })}</dt>
          <dd>{usage.questions_period}</dd>
          <dt>{t("pagesStored")}</dt>
          <dd>{of(usage.pages, usage.page_limit)}</dd>
          <dt>{t("peopleAndInvited", { invited: String(usage.invited) })}</dt>
          <dd>{of(usage.people + usage.invited, usage.member_limit)}</dd>
          <dt>{t("ocrPagesThisMonth", { reserved: String(usage.ocr_reserved) })}</dt>
          <dd>{of(usage.ocr_used, usage.ocr_limit)}</dd>
        </dl>
        <p className="muted">{t("limitsBy")}</p>
      </section>
      <section>
        <h2>{t("answersByProvider", { days })}</h2>
        {usage.providers.length === 0 && <p className="muted">{t("noAnswersYet")}</p>}
        <dl className="facts">
          {usage.providers.map((row) => (
            <div key={row.provider}>
              <dt>{name(row.provider)}</dt>
              <dd>{row.answers}</dd>
            </div>
          ))}
        </dl>
      </section>
      <section>
        <h2>{t("questionsByMember")}</h2>
        <div className="wide">
          <table>
            <thead>
              <tr>
                <th scope="col">{t("email")}</th>
                <th scope="col">{t("todayOfQuota")}</th>
                <th scope="col">{t("lastDays", { days })}</th>
              </tr>
            </thead>
            <tbody>
              {usage.members.map((member) => (
                <tr key={member.email}>
                  <td>
                    <bdi>{member.email}</bdi>
                  </td>
                  <td>{of(member.today, member.daily_quota)}</td>
                  <td>{member.period}</td>
                </tr>
              ))}
              {usage.former_members_period > 0 && (
                <tr>
                  <td>{t("formerMembers")}</td>
                  <td />
                  <td>{usage.former_members_period}</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}

export function Reports({ id }: { id: string }) {
  const { locale, t } = useText();
  const { busy, error, run } = useAction();
  const [reports, setReports] = useState<Report[] | null>(null);
  const base = `/workspaces/${id}/chat/reports`;
  const load = useCallback(async () => setReports(await api<Report[]>("GET", base)), [base]);
  useEffect(() => {
    void run(load);
  }, [load, run]);
  return (
    <section>
      <h2>{t("reports")}</h2>
      <p className="muted">{t("reportsText")}</p>
      <ErrorText code={error} />
      {reports?.length === 0 && <p>{t("noReports")}</p>}
      {reports?.map((report) => (
        <article key={report.id} className="message">
          <p className="who">
            <strong>{t(`reportReason_${report.reason}`)}</strong>{" "}
            <span className="muted">{new Date(report.created_at).toLocaleString(locale)}</span>{" "}
            {report.reviewed && <span className="badge">{t("reviewed")}</span>}
          </p>
          {report.note && (
            <p>
              {t("reportNoteLabel")} <bdi>{report.note}</bdi>
            </p>
          )}
          {report.question && (
            <>
              <p className="who muted">{t("question_asked")}</p>
              <p className="text" dir="auto">
                {report.question}
              </p>
            </>
          )}
          <p className="who muted">{t("answer")}</p>
          <UnderstoodAs text={report.understood_as} />
          <p className="text" dir="auto">
            {report.answer}
          </p>
          {report.citations.length > 0 && (
            <ul className="sources">
              {byDocument(report.citations).map(({ first: citation }) => (
                <li key={citation.marker}>
                  {citation.available ? (
                    <bdi>{citation.title}</bdi>
                  ) : (
                    <span className="muted">{t("sourceRemoved")}</span>
                  )}
                </li>
              ))}
            </ul>
          )}
          <button
            className="link"
            disabled={busy}
            onClick={() =>
              run(async () => {
                await api("PUT", `${base}/${report.id}/review`, { reviewed: !report.reviewed });
                await load();
              })
            }
          >
            {t(report.reviewed ? "markWaiting" : "markReviewed")}
          </button>
        </article>
      ))}
    </section>
  );
}

export function AuditLog({ id }: { id: string }) {
  const { locale, t } = useText();
  const { busy, error, run } = useAction();
  const [entries, setEntries] = useState<AuditEntry[]>([]);
  const [next, setNext] = useState<string | null>(null);
  const load = useCallback(
    async (before: string | null) => {
      const query = before ? `?before=${encodeURIComponent(before)}` : "";
      const page = await api<AuditPage>("GET", `/workspaces/${id}/audit${query}`);
      setEntries((now) => (before ? [...now, ...page.entries] : page.entries));
      setNext(page.next);
    },
    [id],
  );
  useEffect(() => {
    void run(() => load(null));
  }, [load, run]);
  const actor = (entry: AuditEntry) => {
    if (entry.actor === "former_member")
      return t("actor_former_member", { email: entry.actor_email ?? "" });
    if (entry.actor === "member") return <bdi>{entry.actor_email}</bdi>;
    return t(`actor_${entry.actor}`);
  };
  return (
    <section>
      <h2>{t("audit")}</h2>
      <p className="muted">{t("auditText")}</p>
      <ErrorText code={error} />
      <div className="wide">
        <table>
          <thead>
            <tr>
              <th scope="col">{t("auditWhen")}</th>
              <th scope="col">{t("auditWho")}</th>
              <th scope="col">{t("auditWhat")}</th>
              <th scope="col">{t("auditAbout")}</th>
            </tr>
          </thead>
          <tbody>
            {entries.map((entry) => {
              const key = auditKey(entry.action);
              return (
                <tr key={entry.id}>
                  <td>{new Date(entry.created_at).toLocaleString(locale)}</td>
                  <td>{actor(entry)}</td>
                  <td>{key ? t(key) : <bdi>{entry.action}</bdi>}</td>
                  <td>
                    <bdi>{entry.target}</bdi>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {next && (
        <p>
          <button className="link" disabled={busy} onClick={() => run(() => load(next))}>
            {t("showOlder")}
          </button>
        </p>
      )}
    </section>
  );
}
